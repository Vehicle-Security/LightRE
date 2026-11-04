"""Dispatch table 工件层：schema、常用形态快速通道、候选表验证与合并。

分层（V0.4 D5 定型）：
- 本模块只保留**不变量**——tables.json 工件、按 encoding 从 original.so
  重解码并核对落点的验证器、ARM64 编译器 switch 降低形态的快速通道
  （clang/gcc 标准 idiom，非目标特定）。
- **目标特定的检测逻辑不进工具**：混淆/计算型分发由 agent 任务动态生成
  提取代码（analyzers/dispatch_task.py + workflows/dispatch/），
  其产出必须通过本模块验证才进工件（source: agent，附验证记录）。

Ghidra 导出的 opcode 立即数是 VA（base+RVA），assembly.rva 列是镜像相对
地址；所有地址在工件里统一 RVA 空间。
"""

import re
import struct
from pathlib import Path

from utils.records import digest, write_json

BR = re.compile(r'^br x(\d+)$')
ADRP = re.compile(r'^adrp x(\d+),(0x[0-9a-f]+)$')
ADR = re.compile(r'^adr x(\d+),(0x[0-9a-f]+)$')
ADD_IMM = re.compile(r'^add x(\d+),x(\d+),#(0x[0-9a-f]+)$')
ADD_REG = re.compile(r'^add x(\d+),x(\d+),x(\d+)$')
LDRSW = re.compile(r'^ldrsw x(\d+),\[x(\d+), [wx](\d+)(?:, LSL #(0x[0-9a-f]+))?\]$')
LDRX = re.compile(r'^ldr x(\d+),\[x(\d+), [wx](\d+)(?:, LSL #(0x[0-9a-f]+))?\]$')
CMP = re.compile(r'^cmp w(\d+),#(0x[0-9a-f]+|\d+)$')
WINDOW = 8          # br 点向前扫描的指令窗口
MAX_SCAN = 512      # 无边界检查时按落点校验扫描的表项上限


def _function_rows(directory, function):
    """按目录（rva, 指令数）读取函数的汇编行与镜像基址。

    Ghidra 导出的 opcode 立即数是 VA（base+RVA），rva 列是镜像相对地址；
    锚点/表基址必须减 base 归一到 RVA 空间再比较。
    """
    import sqlite3
    with sqlite3.connect((Path(directory) / 'index.sqlite').as_uri() + '?mode=ro', uri=True) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT value FROM metadata WHERE key='base'").fetchone()
        base = int(row['value']) if row else 0
        end = function['rva'] + function['instructions'] * 4
        rows = [(row['rva'], row['opcode']) for row in conn.execute(
            'SELECT rva, opcode FROM assembly WHERE rva>=? AND rva<? ORDER BY rva',
            (function['rva'], end))]
    return rows, base


def _loads(binary):
    """ELF64 PT_LOAD 段表：[(vaddr, file_offset, filesz)]。"""
    data = Path(binary).read_bytes()
    phoff, = struct.unpack_from('<Q', data, 0x20)
    phentsize, phnum = struct.unpack_from('<HH', data, 0x36)
    result = []
    for index in range(phnum):
        fields = struct.unpack_from('<IIQQQQ', data, phoff + index * phentsize)
        if fields[0] == 1:  # PT_LOAD
            result.append((fields[3], fields[2], fields[5]))  # vaddr, offset, filesz
    return result


def _read(binary, loads, vaddr, size):
    """按 vaddr 读原始字节；跨段或越界返回 None。"""
    data = Path(binary).read_bytes()
    for base, offset, filesz in loads:
        if base <= vaddr and vaddr + size <= base + filesz:
            return data[offset + (vaddr - base):offset + (vaddr - base) + size]
    return None


def _resolve_site(rows, index, loads, binary, function_end, base):
    """一个 br 点 → {'table'} 或 None（模式不匹配/表读不出）。"""
    site_rva, opcode = rows[index]
    target = BR.match(opcode)
    if not target:
        return None
    jump_reg = target.group(1)
    window = rows[max(0, index - WINDOW):index + 1]
    # 从 br 向前找：add xJ,xJ,xK ← ldrsw xK,[xT, wW] ← adrp+add/adr xT；锚点 xJ ← adr
    entry_reg = anchor_rva = table_rva = index_reg = None
    width = 4  # ldrsw 形态固定 4 字节有符号相对项；ldr 绝对形态直接不解析
    for rva, code in reversed(window[:-1]):
        if ADD_REG.match(code):
            dst, left, right = ADD_REG.match(code).groups()
            if dst == jump_reg:
                entry_reg = right
                anchor_reg = left
                for rva2, code2 in reversed(window[:-1]):
                    if ADR.match(code2) and ADR.match(code2).group(1) == anchor_reg:
                        anchor_rva = int(ADR.match(code2).group(2), 16) - base
                        break
                    if ADRP.match(code2) and ADRP.match(code2).group(1) == anchor_reg:
                        anchor_rva = int(ADRP.match(code2).group(2), 16) - base
                        break
                break
    if entry_reg is None or anchor_rva is None:
        return None
    for rva, code in window:
        match = LDRSW.match(code) or LDRX.match(code)
        if match and match.group(1) == entry_reg:
            if LDRX.match(code):
                return None  # 8 字节绝对表形态未验证，如实标记未解析
            index_reg = match.group(3)
            base_reg = match.group(2)
            page = pending = None
            for rva2, code2 in window:
                if ADD_IMM.match(code2) and ADD_IMM.match(code2).group(2) == base_reg:
                    pending = int(ADD_IMM.match(code2).group(3), 16)
                if ADRP.match(code2) and ADRP.match(code2).group(1) == base_reg:
                    page = int(ADRP.match(code2).group(2), 16) - base
                if ADR.match(code2) and ADR.match(code2).group(1) == base_reg:
                    page, pending = int(ADR.match(code2).group(2), 16) - base, 0
            if page is None or pending is None:
                return None
            table_rva = page + pending
            break
    if table_rva is None or index_reg is None:
        return None
    count = None
    for rva, code in reversed(window[:-1]):
        match = CMP.match(code)
        if match and match.group(1) == index_reg:
            count = int(match.group(2), 0) + 1
            break
    entries = _read(binary, loads, table_rva, (count or MAX_SCAN) * width)
    if entries is None:
        return None
    if count is None:
        # 无边界检查：按落点校验截断（全部落在函数内才保留）。
        count = 0
        for step in range(MAX_SCAN):
            value = struct.unpack_from('<i' if width == 4 else '<q', entries, step * width)[0]
            destination = anchor_rva + value
            if not (rows[0][0] <= destination < function_end):
                break
            count = step + 1
        if count == 0:
            return None
        entries = entries[:count * width]
    cases = []
    for step in range(count):
        raw = struct.unpack_from('<i' if width == 4 else '<q', entries, step * width)[0]
        destination = anchor_rva + raw
        cases.append({'index': step, 'offset': raw, 'target': destination})
    if not all(rows[0][0] <= case['target'] < function_end for case in cases):
        return None  # 落点出函数范围：模式识别存疑，标记未解析更诚实
    return {'site_rva': site_rva, 'table_rva': table_rva, 'anchor_rva': anchor_rva,
            'entry_width': width, 'count': count, 'cases': cases, 'source': 'rodata'}


def _handlers(cases):
    """case 落点去重排序；size 为到下一落点的估计值（非精确边界）。"""
    targets = sorted({case['target'] for case in cases})
    return [{'entry_rva': rva, 'size_estimate': (targets[i + 1] - rva) if i + 1 < len(targets) else None}
            for i, rva in enumerate(targets)]


def extract(directory, function):
    """提取一个函数的 dispatch 结构；返回工件片段（不写盘）。"""
    directory = Path(directory)
    binary = directory / 'binary/original.so'
    rows, base = _function_rows(directory, function)
    if not rows:
        raise ValueError(f"函数 {function['rva']:#x} 没有汇编行")
    loads = _loads(binary)
    function_end = function['rva'] + function['instructions'] * 4
    tables, resolved = [], set()
    for index, (rva, opcode) in enumerate(rows):
        if not BR.match(opcode):
            continue
        table = _resolve_site(rows, index, loads, binary, function_end, base)
        if table:
            table['handlers'] = _handlers(table['cases'])
            tables.append(table)
            resolved.add(rva)
    sites = [{'rva': rva, 'resolved': rva in resolved}
             for rva, opcode in rows if BR.match(opcode)]
    return {'binary_sha256': digest(binary), 'range': [function['rva'], function_end],
            'sites': sites, 'tables': tables,
            'handlers': [handler for table in tables for handler in table['handlers']]}


def save(directory, function):
    """提取并写入 <分析目录>/dispatch/tables.json（提取器是唯一写入方）。"""
    artifact = extract(directory, function)
    artifact['function'] = function['rva']
    output = Path(directory) / 'dispatch'
    output.mkdir(parents=True, exist_ok=True)
    write_json(output / 'tables.json', artifact)
    return artifact


# ============================================================================
# 候选表验证与合并（agent 产出的唯一入口）
# ============================================================================

ENCODINGS = {'rel32': (4, True), 'abs64': (8, False)}  # 项宽, 是否相对锚点


def decode_entries(raw, encoding, anchor_rva):
    """按声明的编码从原始字节解码表项 → 落点列表。"""
    width, relative = ENCODINGS[encoding]
    targets = []
    for step in range(len(raw) // width):
        value = struct.unpack_from('<i' if width == 4 else '<q', raw, step * width)[0]
        targets.append(anchor_rva + value if relative else value)
    return targets


def validate_candidate(directory, function, site_rvas, candidate):
    """验证 agent 声明的候选表：工具亲自解码字节并核对落点，不信任断言。

    通过返回表条目（含 cases/handlers，source='agent'）；不通过抛 ValueError
    说明原因。落点必须全部在函数范围内且 4 字节对齐；site 必须是当前未解析
    站点之一。
    """
    directory = Path(directory)
    for field in ('site_rva', 'table_rva', 'encoding', 'count'):
        if field not in candidate:
            raise ValueError(f'候选表缺少字段：{field}')
    if candidate['encoding'] not in ENCODINGS:
        raise ValueError(f"未知编码：{candidate['encoding']}（支持 {sorted(ENCODINGS)}）")
    if not 1 <= candidate['count'] <= 4096:
        raise ValueError(f"非法 case 数：{candidate['count']}")
    if candidate['site_rva'] not in site_rvas:
        raise ValueError(f"site {candidate['site_rva']:#x} 不是待解析站点")
    width, relative = ENCODINGS[candidate['encoding']]
    anchor = candidate.get('anchor_rva', 0) if relative else 0
    if relative and 'anchor_rva' not in candidate:
        raise ValueError('rel32 编码必须声明 anchor_rva')
    raw = _read(directory / 'binary/original.so', _loads(directory / 'binary/original.so'),
                candidate['table_rva'], candidate['count'] * width)
    if raw is None:
        raise ValueError(f"表位置 {candidate['table_rva']:#x} 不可读或跨段")
    targets = decode_entries(raw, candidate['encoding'], anchor)[:candidate['count']]
    start = function['rva']
    end = function['rva'] + function['instructions'] * 4
    for target in targets:
        if not (start <= target < end) or target % 4:
            raise ValueError(f'落点 {target:#x} 越界或未对齐（函数 {start:#x}-{end:#x}）')
    cases = [{'index': index, 'target': target}
             for index, target in enumerate(targets)]
    return {'site_rva': candidate['site_rva'], 'table_rva': candidate['table_rva'],
            'anchor_rva': anchor or None, 'entry_width': width,
            'count': candidate['count'], 'cases': cases, 'source': 'agent',
            'encoding': candidate['encoding']}


def merge(artifact, tables):
    """合并已验证的表并更新站点解析状态；返回 (工件, 新解析的 site 数)。"""
    resolved = {table['site_rva'] for table in tables}
    fresh = 0
    for site in artifact['sites']:
        if site['rva'] in resolved and not site['resolved']:
            site['resolved'] = True
            fresh += 1
    for table in tables:
        table['handlers'] = _handlers(table['cases'])
        artifact['tables'].append(table)
    artifact['handlers'] = [handler for table in artifact['tables']
                            for handler in table['handlers']]
    return artifact, fresh
