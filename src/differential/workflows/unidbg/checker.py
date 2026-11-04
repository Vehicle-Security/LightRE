"""Differential checker（固定验收方，标准库实现，安装到差分目录根）。

契约即验收：双侧真实执行（各自 instructions>0 或记录崩溃）、全部 match、
环境缺口清零、candidate 完整性核对，全部编码进 validate()——
checker 不检查的能力都不算差分结论。
"""

import hashlib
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


def validate(observation, run_root):
    if not isinstance(observation, dict):
        return ['Observation must be a JSON object']
    differences = []
    rows = observation.get('differential')
    if not isinstance(rows, list) or not rows:
        return ['Observation must contain a nonempty differential list']
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('rva'), str):
            differences.append('Each differential row requires a string rva')
            continue
        for side in ('original', 'candidate'):
            differences.extend(f'{row["rva"]} {side}: {item}' for item in _executed(row.get(side)))
        if row.get('match') is not True:
            differences.append(f'{row["rva"]}: original and candidate differ')
    gaps = observation.get('missing_environment')
    if gaps != []:
        differences.append('Environment gaps remain; fix the harness before comparing')
    candidate = Path(run_root) / 'candidate.so'
    if not candidate.is_file():
        differences.append('Run did not receive a candidate build (candidate.so missing)')
    elif observation.get('candidate_sha256') != hashlib.sha256(candidate.read_bytes()).hexdigest():
        differences.append('Observed candidate_sha256 differs from the Run candidate')
    return differences
