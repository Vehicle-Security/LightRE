"""差分函数选择与 source/src 模块映射（markers 解析，构建与回流两端共用）。"""

import re
from pathlib import Path

from recovery.markers import comments, decode

BEGIN = '@lightre.begin'
END = '@lightre.end'
SIGNATURE = re.compile(r'^\s*(?:static\s+|inline\s+|__inline__\s+)*'
                       r'(?:const\s+)?(?:unsigned\s+|signed\s+)?(?:struct\s+|enum\s+|union\s+)?'
                       r'[\w\*\s]+?\s+(\w+)\s*\(', re.MULTILINE)
_SKIP = re.compile(r'^\s*(typedef|extern|#|/[/*]|\s*$)', re.MULTILINE)
_FN_SIG = re.compile(r'^\s*(?:(?:\w+)[\s\*]+)+(\w+)\s*\(', re.MULTILINE)
_KEYWORDS = frozenset({'if', 'while', 'for', 'switch', 'return', '__attribute__',
                       'struct', 'union', 'enum', 'typedef', 'extern', 'sizeof'})
_CONTROL = frozenset({'return', 'if', 'while', 'for', 'switch', 'else', 'do',
                      'case', 'goto', 'break', 'continue'})


def _function_name(body):
    """从块正文提取函数名：跳过 typedef/extern/注释和控制流语句，只认带类型前缀的
    定义行（type ... name(）。类型前缀用 \\w+ 至少一个，兼容 Ghidra 占位类型
    （undefined8 等）和 C11 说明符（_Noreturn）；要求至少一个前缀确保不把
    无类型前缀的调用语句（name(args)）误当函数定义。"""
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(('typedef', 'extern ', '#', '//', '/*', '*')):
            continue
        first = stripped.split(None, 1)[0]
        if first in _CONTROL:
            continue
        m = _FN_SIG.match(line)
        if m and m.group(1) not in _KEYWORDS:
            return m.group(1)
    return None

MIN_INSTRUCTIONS = 5
MAX_INSTRUCTIONS = 60


def select(catalog, *, limit=3, min_instructions=MIN_INSTRUCTIONS, max_instructions=MAX_INSTRUCTIONS):
    """从函数目录选首批差分目标：小而确定的内部函数，排除 _init/_fini 类跳板。

    只依赖目录里的 rva/名称/指令数，不做语义判断；函数集是编排方的确定性
    输入，任务创建时固定进契约用例，不属于 agent 的自由度。
    """
    rows = [row for row in catalog['functions']
            if min_instructions <= row['instructions'] <= max_instructions
            and not row['name'].startswith('_')]
    return rows[:limit]


def default_args(count=6):
    """未知 ABI 下的保守参数规格：小立即数 + 零填充缓冲区各半。

    差分只要求两侧物化一致，不要求参数语义真实；harness 按 WORKFLOW.md
    把规格翻译成寄存器（int→x0..x7，scratch→目标进程各自分配的缓冲区）。
    """
    args = []
    for index in range(count):
        args.append({'kind': 'int', 'value': index} if index < 2
                    else {'kind': 'scratch', 'size': 256})
    return args


def module_functions(directory):
    """解析 source/src/*.c：[{module, path, prefix, functions:[{rvas, symbol, id, line, text}]}]。

    symbol 取块内实际定义名（恢复过程可能改名，不信任目录里的原始名）；
    line 是函数体起始行；text 是块原文；prefix 是全部函数块之外的共享
    声明区——合成编译单元 = prefix + 单函数块（D1：编译单元不再绑模块）。
    """
    modules = []
    for path in sorted((Path(directory) / 'source/src').glob('*.c')):
        text = path.read_text(encoding='utf-8')
        spans = list(comments(text))
        found = []
        blocks = []
        for index, (start, end, comment) in enumerate(spans):
            if BEGIN not in comment:
                continue
            meta = decode(comment.split(BEGIN, 1)[1])
            closing = next((first for first, _, value in spans[index + 1:] if END in value), None)
            body_end = closing if closing is not None else len(text)
            body = text[end:body_end]
            symbol = _function_name(body)
            found.append({'rvas': [int(value, 16) for value in meta['origins']],
                          'symbol': symbol,
                          'id': meta['id'],
                          'line': text.count('\n', 0, end) + 1,
                          'text': body})
            total_end = next((last for _, last, value in spans[index + 1:] if END in value),
                             len(text))
            blocks.append((start, total_end))
        if found:
            prefix, cursor = '', 0
            for first, last in blocks:
                prefix += text[cursor:first]
                cursor = last
            prefix += text[cursor:]
            modules.append({'module': path.name, 'path': path, 'prefix': prefix,
                            'functions': found})
    return modules


def symbols_for(modules, rvas):
    """选中的 RVA → source/src 当前定义名；同一标记合并的 RVA 一并命中。"""
    wanted = set(rvas)
    found = {}
    for module in modules:
        for entry in module['functions']:
            if wanted.intersection(entry['rvas']):
                found.update({rva: entry['symbol'] for rva in entry['rvas'] if rva in wanted})
    return found


def _entry_at(module, line):
    entry = None
    for candidate in module['functions']:
        if candidate['line'] <= line:
            entry = candidate
        else:
            break
    return entry


def function_at(module, line):
    """行号 → 覆盖该行的函数主 RVA；函数体之前的共享声明区返回 None。"""
    entry = _entry_at(module, line)
    return entry['rvas'][0] if entry is not None else None


def attribute_lines(module, lines):
    """把编译错误行号归因到函数：返回覆盖这些行的函数 RVA 集合。"""
    rvas = set()
    for line in lines:
        entry = _entry_at(module, line)
        if entry is not None:
            rvas.update(entry['rvas'])
    return rvas
