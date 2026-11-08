"""Differential checker（固定验收方，标准库实现，安装到差分目录根）。

契约即验收：双侧真实执行（各自 instructions>0 或记录崩溃）、全部 match、
环境缺口清零、candidate 完整性核对，全部编码进 validate()——
checker 不检查的能力都不算差分结论。
"""

import hashlib
import json
from pathlib import Path


def normalize(request, base=None):
    """校验差分用例格式并物化输入；其余语义与 rehost.contract.normalize_request 一致。"""
    if not isinstance(request, dict):
        raise ValueError('Request must be a JSON object')
    rva = request.get('rva')
    if not isinstance(rva, str) or not rva.startswith('0x'):
        raise ValueError('Differential case requires a hex rva like "0x76e0"')
    args = request.get('args', [])
    if not isinstance(args, list) or len(args) > 8:
        raise ValueError('args must be a list of at most 8 register arguments')
    for arg in args:
        if not isinstance(arg, dict):
            raise ValueError('Each argument must be an object')
        if arg.get('kind') == 'int' and type(arg.get('value')) is int and 0 <= arg['value'] < 2 ** 64:
            continue
        if arg.get('kind') == 'scratch' and type(arg.get('size')) is int and 0 < arg['size'] <= 65536:
            continue
        raise ValueError('Argument must be {"kind":"int","value":u64} or {"kind":"scratch","size":bytes}')
    request = dict(request)
    origin = None
    if 'input_hex' in request and 'input_file' in request:
        raise ValueError('Provide at most one of input_file or input_hex')
    if 'input_file' in request:
        path = (Path(base or Path.cwd()) / request.pop('input_file')).resolve()
        data = path.read_bytes()
        origin = {'path': str(path), 'sha256': hashlib.sha256(data).hexdigest()}
        request['input_file'] = 'input.bin'
        request['input_sha256'] = origin['sha256']
    elif 'input_hex' in request:
        data = bytes.fromhex(request.pop('input_hex'))
        request['input_file'] = 'input.bin'
        request['input_sha256'] = hashlib.sha256(data).hexdigest()
    else:
        data = b''
    return request, data, origin


def expected(normalized, data, rows):
    return {'status': 'returned'}


def _executed(side):
    """一侧必须真实执行：正常返回带指令数，或如实记录崩溃位置。"""
    if not isinstance(side, dict):
        return ['side must be an execution record']
    if isinstance(side.get('crash'), str) and side['crash']:
        return []
    instructions = side.get('instructions')
    if type(instructions) is not int or instructions <= 0:
        return ['side reports no real execution (instructions missing)']
    return []


def _request(root):
    """Read the immutable request snapshot when validating a real Run."""
    try:
        value = json.loads((Path(root) / 'request.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _semantic_differences(rva, original, candidate):
    """Recompute observable equality; never trust the harness ``match`` bit."""
    differences = []
    for name, side in (('original', original), ('candidate', candidate)):
        differences.extend(f'{rva} {name}: {item}' for item in _executed(side))
    if not isinstance(original, dict) or not isinstance(candidate, dict):
        return differences
    original_crash = original.get('crash')
    candidate_crash = candidate.get('crash')
    if original_crash or candidate_crash:
        if not (isinstance(original_crash, str) and original_crash
                and isinstance(candidate_crash, str) and candidate_crash):
            differences.append(f'{rva}: one side crashed and the other returned')
        elif original_crash != candidate_crash:
            differences.append(f'{rva}: crash observations differ')
        return differences
    observed = False
    for field in ('return', 'buffers'):
        present = field in original or field in candidate
        if not present:
            continue
        observed = True
        if field not in original or field not in candidate:
            differences.append(f'{rva}: {field} missing on one side')
        elif original[field] != candidate[field]:
            differences.append(f'{rva}: {field} differs')
    if not observed:
        differences.append(f'{rva}: no comparable return, buffer, or crash observation')
    return differences


def validate(observation, run_root):
    if not isinstance(observation, dict):
        return ['Observation must be a JSON object']
    differences = []
    rows = observation.get('differential')
    if not isinstance(rows, list) or not rows:
        return ['Observation must contain a nonempty differential list']
    request = _request(run_root)
    if request is not None and len(rows) != 1:
        differences.append('Observation must contain exactly one row for the saved request')
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('rva'), str):
            differences.append('Each differential row requires a string rva')
            continue
        rva = row['rva']
        # ``match`` is only a consistency claim from the harness.  It is never
        # sufficient to establish equality (the semantic checks below do that),
        # but an explicit false claim must still fail validation so stale or
        # contradictory observations cannot be published as a pass.
        if 'match' in row and row.get('match') is not True:
            differences.append(f'{rva}: original and candidate differ')
        if request is not None:
            expected_rva = request.get('rva')
            if isinstance(expected_rva, str):
                try:
                    if int(rva, 0) != int(expected_rva, 0):
                        differences.append(f'{rva}: row RVA differs from the saved request')
                except ValueError:
                    differences.append(f'{rva}: invalid hexadecimal RVA')
            else:
                differences.append('Saved request has no valid rva')
            if 'args' in request and row.get('args') != request['args']:
                differences.append(f'{rva}: row arguments differ from the saved request')
        differences.extend(_semantic_differences(rva, row.get('original'), row.get('candidate')))
    gaps = observation.get('missing_environment')
    if gaps != []:
        differences.append('Environment gaps remain; fix the harness before comparing')
    candidate = Path(run_root) / 'candidate.so'
    if not candidate.is_file():
        differences.append('Run did not receive a candidate build (candidate.so missing)')
    elif observation.get('candidate_sha256') != hashlib.sha256(candidate.read_bytes()).hexdigest():
        differences.append('Observed candidate_sha256 differs from the Run candidate')
    return differences
