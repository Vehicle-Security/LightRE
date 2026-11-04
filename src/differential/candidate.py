"""candidate SO 构建：按选中函数抽合成编译单元，clang 交叉编译 + lld 链接。

编译单元是函数/块（模块共享声明前缀拼入），不是 Ghidra 分组模块——
一个未恢复的函数没有资格挡住已恢复的函数（AES 教训，V0.4 D1）。
构建失败是差分闭环的第一类反例：错误原文随清单交给编排方回流 Recovery。
当前候选通过 candidates/current.so 原子替换，manifest 同步写入 current.json。
"""

import os
import re
import shutil
import tempfile
import time
from pathlib import Path

from rehost.storage import execute, identifier, succeeded
from utils.records import digest, write_json

from .functions import module_functions

TARGET = 'aarch64-unknown-linux-gnu'
# -ferror-limit=0：一轮编译暴露单元内全部错误；-w 保留（反例只要 error）。
COMPILE = ['--target=' + TARGET, '-c', '-O0', '-fPIC', '-w', '-std=gnu11', '-ferror-limit=0']
LINK = ['--target=' + TARGET, '-shared', '-fuse-ld=lld']
ERROR_LINE = re.compile(r'^([\w./+-]+\.c):(\d+):\d+: (?:fatal )?error:.*$', re.M)
MAX_EXCERPT = 15


def _tail(path, limit=4000):
    try:
        text = Path(path).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return ''
    return text[-limit:]


def _units(analysis, selected):
    """选中函数 → 合成编译单元：共享声明前缀 + 单函数块。

    没有代码块的选中函数不产生单元（连恢复产物都没有），由 manifest 的
    selected.present=False 如实报告，编排方按反例回流。
    """
    wanted = {row['rva'] for row in selected}
    units = []
    for module in module_functions(analysis):
        for function in module['functions']:
            if wanted.intersection(function['rvas']):
                units.append({
                    'unit': f"u-{function['rvas'][0]:08x}.c",
                    'module': module['module'],
                    'rvas': sorted(function['rvas']),
                    'source': module['prefix'].rstrip() + '\n\n'
                              + function['text'].strip() + '\n'})
    return units


def _symbols(binary, build, *, timeout=60):
    """readelf 解析 candidate 的 dynsym → (已定义 FUNC 符号, UND FUNC 符号)。"""
    record = execute(['readelf', '-W', '--dyn-syms', binary.name], build, build / 'symbols',
                     timeout=timeout)
    defined, undefined = set(), set()
    if succeeded(record):
        for row in _tail(build / 'symbols/stdout.log', limit=200000).splitlines():
            fields = row.split()
            if len(fields) >= 8 and fields[3] == 'FUNC':
                name = fields[7].split('@')[0]
                (undefined if fields[6] == 'UND' else defined).add(name)
    return sorted(defined), sorted(undefined)


def _redirects(analysis, missing):
    """candidate 的 UND 函数符号 → original RVA（同名源码块的主 origins）。

    增量替换（模式 C）与未恢复依赖逃逸共用这张表：函数与数据只有一份
    真身（original），candidate 只声明引用。源码里没有同名定义的 UND
    （libc 等）不进表，由运行时环境（unidbg libc）解析。
    """
    table = {}
    for module in module_functions(analysis):
        for function in module['functions']:
            if function['symbol'] in missing:
                table[function['symbol']] = function['rvas'][0]
    return table


def build_candidate(analysis, diff_directory, *, clang='clang', selected=(),
                    timeout=120, cancelled=lambda: False):
    """逐单元编译并链接 candidate；无论成败都留独立构建目录与 manifest。

    返回 {'ok', 'build', 'manifest', 'failures': [{module, error, rvas, excerpt}]}。
    单元内全部编译错误归因到该单元的函数（每单元一个函数，无需行号映射）。
    """
    analysis = Path(analysis)
    if not module_functions(analysis):
        raise ValueError('source/src 不含任何 @lightre.begin 函数块，无法构建 candidate')
    build = Path(diff_directory) / 'candidates' / identifier()
    units_dir = build / 'units'
    (build / 'objects').mkdir(parents=True)
    units_dir.mkdir(parents=True)

    results = {}
    failures = []
    objects = []
    for unit in _units(analysis, selected):
        source = units_dir / unit['unit']
        source.write_text(unit['source'], encoding='utf-8')
        record = execute([clang, *COMPILE, '-o', str(build / 'objects' / f"{unit['unit']}.o"),
                          unit['unit']],
                         units_dir, build / Path(unit['unit']).stem,
                         timeout=timeout, cancelled=cancelled)
        error = _tail(build / Path(unit['unit']).stem / 'stderr.log')
        entry = {'module': unit['module'], 'rvas': unit['rvas'], 'ok': succeeded(record),
                 'status': record['status'], 'sha256': digest(source)}
        if entry['ok']:
            objects.append(build / 'objects' / f"{unit['unit']}.o")
        else:
            entry['error'] = error
            diagnostics = [match.group(0).strip()
                           for match in ERROR_LINE.finditer(error)][:MAX_EXCERPT]
            failures.append({'module': unit['module'], 'error': error,
                             'rvas': sorted(unit['rvas']),
                             'excerpt': {f'{rva:#x}': diagnostics for rva in unit['rvas']}})
        results[unit['unit']] = entry

    linked = None
    manifest = {'id': build.name, 'at': time.time(), 'compiler': clang,
                'units': results, 'symbols': []}
    if objects:
        link = execute([clang, *LINK, '-o', 'candidate.so',
                        *(str(path) for path in objects)],
                       build, build / 'link', timeout=timeout, cancelled=cancelled)
        manifest['link'] = {key: link[key] for key in ('status', 'exit_code')}
        if succeeded(link):
            linked = build / 'candidate.so'
            defined, undefined = _symbols(linked, build)
            manifest['symbols'] = defined
            manifest['redirects'] = _redirects(analysis, set(undefined) - set(defined))
    manifest['selected'] = [{'rva': row['rva'], 'symbol': row.get('symbol'),
                             'present': bool(row.get('symbol') and
                                             row['symbol'] in manifest['symbols'])}
                            for row in selected]
    write_json(build / 'manifest.json', manifest)
    if linked is not None:
        # 原子替换当前候选：运行方只认 current.so/current.json，不感知构建历史。
        shutil.copyfile(linked, build / 'current.so')
        os.replace(build / 'current.so', build.parent / 'current.so')
        write_json(build / 'current.json', {'build': str(build), 'id': build.name,
                                            'candidate_sha256': digest(linked),
                                            'redirects': manifest.get('redirects', {})})
        os.replace(build / 'current.json', build.parent / 'current.json')
    return {'ok': linked is not None and (not manifest['selected']
                                          or all(row['present'] for row in manifest['selected'])),
            'build': build, 'manifest': manifest, 'failures': failures}


def check_units(analysis, rvas, *, clang='clang', timeout=60):
    """按 RVA 试编译合成单元；返回 [{'rva', 'error'}]（只含失败者）。

    Recovery 内环编译验收（V0.4 D2）用：发布过的函数立即试编译，
    错误原文即时回灌同一任务谱系，不等差分的跨任务慢反馈。
    没有代码块的 RVA 不产生结果（没有可编译的对象）。
    """
    analysis = Path(analysis)
    units = _units(analysis, [{'rva': rva} for rva in rvas])
    if not units:
        return []
    failures = []
    with tempfile.TemporaryDirectory(prefix='lightre-compile-check-') as temporary:
        root = Path(temporary)
        for unit in units:
            source = root / unit['unit']
            source.write_text(unit['source'], encoding='utf-8')
            record = execute([clang, *COMPILE, '-o', str(root / f'{unit["unit"]}.o'),
                              unit['unit']],
                             root, root / Path(unit['unit']).stem,
                             timeout=timeout)
            if not succeeded(record):
                failures.append({'rva': unit['rvas'][0],
                                 'error': _tail(root / Path(unit['unit']).stem / 'stderr.log')})
    return failures
