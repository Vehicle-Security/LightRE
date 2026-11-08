"""candidate SO 构建：按选中函数抽合成编译单元，clang 交叉编译 + lld 链接。

编译单元是函数/块（模块共享声明前缀拼入），不是 Ghidra 分组模块——
一个未恢复的函数没有资格挡住已恢复的函数。
构建失败是差分闭环的第一类反例：错误原文随清单交给编排方回流 Recovery。
当前候选通过 candidates/current.so 原子替换，manifest 同步写入 current.json。

编译单元预处理（undeclared function 自动修复）：
扫描函数体中所有调用但未声明的外部符号，从 workspace 的函数符号表里找到对应 RVA
和签名，自动在编译单元顶部插入 extern 声明。覆盖不了的（签名未知）保留原样，
让 clang 的错误信息进反例回流。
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
# -ferror-limit=0：一轮编译暴露单元内全部错误；-w 关闭所有警告（反例只要 error）。
# -Wno-int-conversion：LP64 上 long↔指针 同宽，隐式转换行为等价；作为 error 会挡住
#   行为正确的恢复产物进差分，降为 noise 由 -w 兜底。
COMPILE = ['--target=' + TARGET, '-c', '-O0', '-fPIC', '-w', '-std=gnu11',
           '-ferror-limit=0', '-Wno-int-conversion', '-Wno-incompatible-function-pointer-types',
           '-Wno-incompatible-pointer-types']
LINK = ['--target=' + TARGET, '-shared', '-fuse-ld=lld', '-nostartfiles', '-nostdlib']
ERROR_LINE = re.compile(r'^([\w./+-]+\.c):(\d+):\d+: (?:fatal )?error:.*$', re.M)
MAX_EXCERPT = 15


def _tail(path, limit=4000):
    try:
        text = Path(path).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return ''
    return text[-limit:]


CALL_RE = re.compile(r'\b([A-Za-z_]\w+)\s*\(')
# 函数声明行：extern/static/inline 关键字开头，后面跟 name(；不用贪婪 .* 以防
# 匹配 void (*callback) 中的 void 而不是真正的函数名。
_DECL_LINE_RE = re.compile(
    r'^\s*(?:extern\s+|static\s+|inline\s+)*'   # 可选存储类
    r'(?:[\w\*]+\s+)*'                            # 返回类型
    r'(\w+)\s*\(',                                # 函数名 (
    re.MULTILINE)
# 定义行：non-static/extern 的普通函数定义，以 name(...) { 结尾（同行大括号）
_DEF_LINE_RE = re.compile(r'^\s*.*?(\w+)\s*\([^;]*\)\s*\{', re.MULTILINE)
# C 关键字及类型不是函数名
_KEYWORDS = frozenset({
    'if', 'while', 'for', 'switch', 'return', 'sizeof', 'defined',
    'NULL', 'true', 'false', 'void', 'int', 'long', 'short', 'char',
    'float', 'double', 'struct', 'union', 'enum', 'typedef', 'extern',
    'static', 'inline', 'const', 'unsigned', 'signed',
})

# 标准类型头 + Ghidra 类型回退：为每个编译单元自动插入。
# 只含 stdint.h/stddef.h（不声明会冲突的 libc 函数），其余 Ghidra 残留类型用
# 不透明 typedef 兜底——FILE/__jmp_buf_tag 用前向声明（只取指针不解引用即可编译），
# 避免引入 stdio.h/setjmp.h 的函数声明与恢复产物自己的 extern 重复声明冲突。
_STD_PREAMBLE = (
    '#include <stdint.h>\n'
    '#include <stddef.h>\n'
    '#include <stdbool.h>\n'
    'struct __sFILE; typedef struct __sFILE FILE;\n'
    'struct __jmp_buf_tag; typedef struct __jmp_buf_tag __jmp_buf_tag;\n'
    'typedef unsigned int undefined4;\n'
    'typedef unsigned short undefined2;\n'
    'typedef unsigned char undefined1;\n'
    'typedef unsigned long long undefined8;\n'
    'typedef unsigned int uint;\n'
    'typedef unsigned long ulong;\n'
    'typedef unsigned short ushort;\n'
    'typedef unsigned char byte;\n'
    'typedef unsigned short word;\n'
    'typedef unsigned int dword;\n'
    'typedef unsigned long long qword;\n'
    'typedef void (*code)(void);\n'
)


def _declared_names(source):
    """从源码中提取已声明或定义的函数名集合（含 extern/static 声明和普通定义）。"""
    names = set()
    for line in source.splitlines():
        s = line.strip()
        if not s or s.startswith(('#', '//', '/*', '*')):
            continue
        # 方法 A：含 extern/static/inline 开头的声明
        if 'extern' in s or 'static' in s:
            for m in re.finditer(r'\b(\w+)\s*\(', s):
                n = m.group(1)
                if n not in _KEYWORDS:
                    names.add(n)
        # 方法 B：普通函数定义行（含 `{`）
        if '{' in s:
            m = _DEF_LINE_RE.match(line)
            if m and m.group(1) not in _KEYWORDS:
                names.add(m.group(1))
    return names


def _missing_externs(source, all_symbols):
    """函数体里调用了但没有声明/定义的符号 → {name: 函数信息}。"""
    declared = _declared_names(source)
    called = {n for n in CALL_RE.findall(source) if n not in _KEYWORDS}
    missing = {}
    for name in called - declared:
        if name in all_symbols:
            missing[name] = all_symbols[name]
    return missing


def _extern_decl(name, fn_info):
    """从函数信息提取合法 extern 声明；失败则返回 None。

    签名可能跨多行（如 `char *foo(void *a,\n        int b) {`），需要累积到含 `{`
    的行为止，再截取 `{` 之前的部分。函数块顶部可能有 #include 和 struct/typedef
    声明区，需跳过直到遇到真正的函数定义行。
    """
    accumulated = ''
    skip_depth = 0  # 嵌套 struct/typedef 块深度（花括号计数）
    for line in fn_info['text'].splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(('#', '//', '/*', '*')):
            continue
        # 跳过 typedef/struct/enum 声明区（在函数定义之前的前置声明）
        if not accumulated and (stripped.startswith('typedef')
                                or stripped.startswith('struct ')
                                or stripped.startswith('enum ')
                                or stripped.startswith('union ')):
            skip_depth += stripped.count('{') - stripped.count('}')
            continue
        if skip_depth > 0:
            skip_depth += stripped.count('{') - stripped.count('}')
            continue
        # 函数定义行之前可能还有 extern 数据声明等以 ; 结尾的声明行，跳过
        if not accumulated and stripped.startswith('extern ') and stripped.endswith(';'):
            continue
        if not accumulated:
            accumulated = stripped
        else:
            accumulated += ' ' + stripped
        if '{' in accumulated:
            sig = accumulated.split('{')[0].strip()
            sig = re.sub(r'\s+', ' ', sig).strip()
            # 替换块内局部类型（rva_XXXX_ 前缀，只在本块有效）为 void *，
            # 避免 extern 声明注入到其他编译单元时产生 unknown type name 错误。
            sig = re.sub(r'\brva_[0-9a-f]+_\w+\s*\*', 'void *', sig)
            sig = re.sub(r'\brva_[0-9a-f]+_\w+\b', 'long', sig)
            if sig.endswith(')') and name in sig:
                return f'extern {sig};'
            return None
    return None


def _units(analysis, selected):
    """选中函数 → 合成编译单元：共享声明前缀 + 单函数块。

    自动补 extern 声明：扫描函数体中调用但未声明的符号，从 workspace 的函数
    符号表里找对应 RVA 和签名，在单元顶部插入 extern 声明。覆盖不了的保留
    原样，让 clang 的错误信息进反例回流。
    """
    wanted = {row['rva'] for row in selected}
    # 建全局符号表：symbol → {'module', 'rvas', 'text'}
    mods = module_functions(analysis)
    all_symbols = {}
    for module in mods:
        for function in module['functions']:
            if function.get('symbol'):
                all_symbols[function['symbol']] = function
    units = []
    for module in mods:
        for function in module['functions']:
            if wanted.intersection(function['rvas']):
                source = module['prefix'].rstrip() + '\n\n' + function['text'].strip() + '\n'
                # 自动补 extern 声明（对真正 missing 的符号才插入）
                missing = _missing_externs(source, all_symbols)
                if missing:
                    extra = [decl for name, fn_info in sorted(missing.items())
                             if (decl := _extern_decl(name, fn_info)) is not None]
                    if extra:
                        source = '\n'.join(extra) + '\n\n' + source
                # 标准类型头放最前；若 source 已 include 了会冲突的标准头则从 preamble 中去掉对应的前向声明
                preamble = _STD_PREAMBLE
                if '#include <stdio.h>' in source:
                    preamble = preamble.replace('struct __sFILE; typedef struct __sFILE FILE;\n', '')
                if '#include <setjmp.h>' in source or 'jmp_buf' in source:
                    preamble = preamble.replace('struct __jmp_buf_tag; typedef struct __jmp_buf_tag __jmp_buf_tag;\n', '')
                source = preamble + source
                units.append({
                    'unit': f"u-{function['rvas'][0]:08x}.c",
                    'module': module['module'],
                    'rvas': sorted(function['rvas']),
                    'source': source})
    return units


def _symbols(binary, build, *, timeout=60):
    """readelf 解析 candidate 的 dynsym。

    返回 (已定义 FUNC 符号, 全部 UND 符号)。UND 取 FUNC+OBJECT+NOTYPE 全集，
    因为模式 C 重定向要覆盖数据符号（DAT_/PTR_/LAB_）与函数符号——它们都是
    Ghidra 自动名引用，只有一份真身在 original。
    """
    record = execute(['readelf', '-W', '--dyn-syms', binary.name], build, build / 'symbols',
                     timeout=timeout)
    defined, undefined = set(), set()
    if succeeded(record):
        for row in _tail(build / 'symbols/stdout.log', limit=200000).splitlines():
            fields = row.split()
            if len(fields) >= 8:
                name = fields[7].split('@')[0]
                if not name or name.isupper() or name in ('NULL', 'TRUE', 'FALSE'):
                    continue
                if fields[6] == 'UND':
                    undefined.add(name)
                elif fields[3] == 'FUNC':
                    defined.add(name)
    return sorted(defined), sorted(undefined)


# Ghidra image base（VA = RVA + IMAGE_BASE）。
IMAGE_BASE = 0x100000
_FUN_NAME = re.compile(r'^FUN_0*([0-9a-fA-F]+)$')
_DATLAB_NAME = re.compile(r'^(?:DAT|LAB)_0*([0-9a-fA-F]+)$')
_PTR_VA = re.compile(r'^PTR_(.+)_([0-9a-fA-F]{8})$')
_FCN_NAME = re.compile(r'^(?:fcn|sub)_0*([0-9a-fA-F]+)$')
_RVA_SUFFIX = re.compile(r'_rva_0*([0-9a-fA-F]+)$')
_HEX_SUFFIX = re.compile(r'_0*([0-9a-fA-F]{3,8})$')


def _function_catalog(analysis):
    """分析目录的函数目录 → (rva→name, name→rva)，来自 index.sqlite.functions。

    目录含全部函数（含未恢复的 fcn_ 自动名），用于校验按名字解析出的 RVA
    是否真实存在（防止把非 RVA 的十六进制后缀误当 RVA）。
    """
    import sqlite3
    database = Path(analysis) / 'index.sqlite'
    if not database.is_file():
        return {}, {}
    rva2name, name2rva = {}, {}
    with sqlite3.connect(str(database)) as connection:
        for rva, name in connection.execute('select rva, name from functions'):
            rva2name[rva] = name
            name2rva[name] = rva
    return rva2name, name2rva


def _libc_slots(original_so, build, *, timeout=60):
    """original 的 GOT 槽位：libc 符号名 → 槽位 RVA（readelf -r 解析）。

    用于无地址后缀的 PTR_<libcname> 引用（如 PTR___cxa_atexit）——其 RVA 无法
    从名字提取，改从 original 的重定位表反查 GOT 槽偏移，重定向到 original 的槽
    （unidbg 加载时已把槽填为 libc 实现地址）。
    """
    record = execute(['readelf', '-W', '-r', str(original_so)], build, build / 'relocs',
                     timeout=timeout)
    slots = {}
    if succeeded(record):
        for row in _tail(build / 'relocs/stdout.log', limit=200000).splitlines():
            fields = row.split()
            # 形如：Offset Info Type Value Name@LIBC + 0
            if len(fields) >= 5 and fields[2] in ('R_AARCH64_JUMP_SLOT', 'R_AARCH64_GLOB_DAT'):
                offset = int(fields[0], 16)
                name = fields[4].split('@')[0]
                slots[name] = offset
    return slots


def _derive_rva(name, rva2name, name2rva, libc_slots, recovered_sym2rva):
    """从符号名解析 RVA；解析不出返回 None（保留 UND，运行时如实记录）。

    优先级：恢复目录同名精确命中 → Ghidra 自动名按约定解析 → libc GOT 槽反查。
    全部基于当前二进制与可追溯的重定位/目录，不引入目标语义先验。
    """
    if name in recovered_sym2rva:
        return recovered_sym2rva[name]
    m = _FUN_NAME.match(name)
    if m:
        rva = int(m.group(1), 16) - IMAGE_BASE
        return rva if rva in rva2name else None
    m = _DATLAB_NAME.match(name)
    if m:
        return int(m.group(1), 16) - IMAGE_BASE
    m = _PTR_VA.match(name)
    if m:
        return int(m.group(2), 16) - IMAGE_BASE
    m = _FCN_NAME.match(name)
    if m:
        rva = int(m.group(1), 16)
        return rva if rva in rva2name else None
    m = _RVA_SUFFIX.search(name)
    if m:
        return int(m.group(1), 16)
    if name.startswith('PTR_'):
        tail = name[4:]
        if tail in libc_slots:
            return libc_slots[tail]
        return None
    m = _HEX_SUFFIX.search(name)
    if m:
        cand = int(m.group(1), 16)
        if cand in rva2name:
            return cand
    return None


def _redirects(analysis, missing, original_so, build):
    """candidate 的 UND 符号 → original RVA（模式 C 增量替换表）。

    函数与数据只有一份真身（original）；candidate 只声明引用。Ghidra 自动名
    （FUN_/fcn_/sub_/DAT_/PTR_/LAB_）与恢复改名单靠名字提取 RVA，libc GOT 槽
    从 original 重定位表反查。提取不出的 UND 不进表，由运行时（unidbg libc 或
    差分反例）决定，harness 不预先判 build 失败。
    """
    rva2name, name2rva = _function_catalog(analysis)
    recovered_sym2rva = {}
    for module in module_functions(analysis):
        for function in module['functions']:
            if function.get('symbol'):
                recovered_sym2rva[function['symbol']] = function['rvas'][0]
    libc_slots = _libc_slots(original_so, build)
    table = {}
    for name in sorted(missing):
        rva = _derive_rva(name, rva2name, name2rva, libc_slots, recovered_sym2rva)
        if rva is not None:
            table[name] = rva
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
    computed_units = list(_units(analysis, selected))  # 只算一次，供编译循环和链接错误归因共用
    unit_by_name = {u['unit']: u for u in computed_units}
    for unit in computed_units:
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
            manifest['redirects'] = _redirects(analysis, set(undefined) - set(defined),
                                               Path(diff_directory) / 'binary/original.so', build)
        else:
            # 链接失败：把涉及的目标文件归因为编译单元反例，使差分反例覆盖链接错误。
            link_stderr = _tail(build / 'link' / 'stderr.log')
            _UNIT_OBJ_RE = re.compile(r'objects/(u-[0-9a-f]+\.c)\.o')
            seen_units: set[str] = set()
            for obj_name in _UNIT_OBJ_RE.findall(link_stderr):
                if obj_name in seen_units:
                    continue
                seen_units.add(obj_name)
                unit = unit_by_name.get(obj_name)
                if unit is None:
                    continue
                failures.append({'module': unit['module'], 'error': link_stderr,
                                 'rvas': sorted(unit['rvas']),
                                 'excerpt': {f'{rva:#x}': [
                                     'linker error: relocation cannot be used in shared library '
                                     '(non-PIC asm or absolute data reference); '
                                     'rewrite inline asm as C or use GOT-relative asm modifiers'
                                 ] for rva in unit['rvas']}})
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
