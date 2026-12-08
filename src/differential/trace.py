"""执行 trace 采集与格式化：给 Recovery 提供真实行为证据。

不修改已验收的业务 harness——trace 由差分 harness 的状态注入模式（B）
采集：对目标 RVA 注入入口状态 → 执行 → 记录寄存器/内存/调用轨迹。
产出的 trace 写入 workspace，作为 Recovery 的第三种输入（input_mode=trace），
与汇编一起给 LLM 翻译，不再依赖 Ghidra 伪代码或全量批量恢复。
"""

import json
import re
import time
from pathlib import Path

from utils.records import read_json, write_json

TRACE_FIELDS = ('rva', 'entry_registers', 'exit_registers', 'memory_accesses',
                'call_targets', 'instructions_executed', 'crash')
JUMP_FIELDS = ('jumps', 'jump_trace_complete')


def trace_path(directory, rva):
    """单函数 trace 的存储路径：<分析目录>/traces/<rva>.json。"""
    return Path(directory) / 'traces' / f'{rva:#010x}.json'


def save_trace(directory, rva, trace):
    """保存单函数 trace；校验关键字段存在。"""
    missing = [field for field in TRACE_FIELDS if field not in trace]
    if missing:
        raise ValueError(f'trace 缺少字段：{missing}')
    if not isinstance(trace['entry_registers'], dict):
        raise ValueError('entry_registers 必须是寄存器字典')
    if not isinstance(trace['memory_accesses'], list):
        raise ValueError('memory_accesses 必须是列表')
    # Older saved traces remain readable, but new collectors must publish an
    # ordered jump stream and an explicit completeness bit.  Keep the legacy
    # shape accepted for migration and unit-test fixtures.
    if 'jumps' in trace and not isinstance(trace['jumps'], list):
        raise ValueError('jumps 必须是列表')
    if 'dropped_jumps' in trace and (type(trace['dropped_jumps']) is not int
                                     or trace['dropped_jumps'] < 0):
        raise ValueError('dropped_jumps 必须是非负整数')
    if trace.get('jump_trace_complete') is True and 'jumps' not in trace:
        raise ValueError('jump_trace_complete=true 时必须包含 jumps')
    if trace.get('jump_trace_complete') is True and trace.get('dropped_jumps', 0) != 0:
        raise ValueError('完整跳转 trace 不能包含 dropped_jumps')
    for jump in trace.get('jumps', []):
        if not isinstance(jump, dict):
            raise ValueError('每个 jump 必须是对象')
        for field in ('pc', 'mnemonic', 'target_kind'):
            if field not in jump:
                raise ValueError(f'jump 缺少字段：{field}')
    path = trace_path(directory, rva)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, trace)
    return path


def load_trace(directory, rva):
    """读取单函数 trace；不存在返回 None。"""
    path = trace_path(directory, rva)
    if not path.exists():
        return None
    return read_json(path)


def _register_order(name):
    """按 ARM64 编号排序（x0, x1, …, x10）：字典序会把 x10–x19 排到 x2 之后，
    截断时挤掉 x3–x7 这些参数寄存器。通用寄存器在前，其余按名称。"""
    match = re.fullmatch(r'([xw])(\d+)', str(name))
    if match:
        return (0, int(match[2]), match[1])
    return (1, 0, str(name))


def _registers(registers, limit=12):
    names = sorted(registers, key=_register_order)
    text = ', '.join(f'{name}={registers[name]}' for name in names[:limit])
    if len(names) > limit:
        text += f', … 共 {len(names)} 个'
    return text


def format_trace_for_prompt(trace):
    """把 trace 格式化成 prompt 友好的文本块。

    给 LLM 的是"这个函数实际做了什么"的证据：入口寄存器、出口寄存器、
    内存访问、调用目标、控制转移和执行指令数。跳转流只保留控制转移指令，
    不展开所有普通指令，既能定位 dispatch 路径，又避免把无关指令填满上下文。
    """
    lines = []
    rva = trace.get('rva', '?')
    lines.append(f'### 执行 trace（RVA {rva}）')
    entry = trace.get('entry_registers', {})
    if entry:
        lines.append(f'入口寄存器：{_registers(entry)}')
    exit_regs = trace.get('exit_registers', {})
    if exit_regs:
        lines.append(f'出口寄存器：{_registers(exit_regs)}')
    calls = trace.get('call_targets', [])
    if calls:
        lines.append('调用目标：')
        for call in calls[:10]:
            target = call.get('rva', call.get('target', '?'))
            args = call.get('args', [])
            ret = call.get('return')
            line = f'  → {target}'
            if args:
                line += f'({", ".join(str(a) for a in args[:4])}'
                if len(args) > 4:
                    line += ', …'
                line += ')'
            if ret is not None:
                line += f' → {ret}'
            lines.append(line)
    mem = trace.get('memory_accesses', [])
    if mem:
        lines.append(f'内存访问（{len(mem)} 次）：')
        for access in mem[:8]:
            kind = access.get('kind', '?')
            addr = access.get('addr', '?')
            size = access.get('size', '?')
            value = access.get('value', '')
            lines.append(f'  {kind} {addr} (size={size}){f" = {value}" if value else ""}')
        if len(mem) > 8:
            lines.append(f'  … 共 {len(mem)} 次')
    jumps = trace.get('jumps', [])
    if jumps:
        status = '完整' if trace.get('jump_trace_complete') else '可能截断'
        lines.append(f'控制转移（{len(jumps)} 次，{status}）：')
        for jump in jumps[:24]:
            pc = jump.get('pc_rva', jump.get('pc', '?'))
            target = jump.get('target_rva', jump.get('target', '?'))
            kind = jump.get('target_kind', '?')
            taken = jump.get('taken')
            suffix = '' if taken is None else f' taken={str(taken).lower()}'
            lines.append(f'  {pc}: {jump.get("mnemonic", "?")} -> {target} ({kind}){suffix}')
        if len(jumps) > 24:
            lines.append(f'  … 共 {len(jumps)} 次')
    elif trace.get('jump_trace_complete') is False:
        lines.append('控制转移：采集器未能提供跳转事件（trace 不完整）')
    crash = trace.get('crash')
    if crash:
        lines.append(f'崩溃：{crash}')
    lines.append(f'执行指令数：{trace.get("instructions_executed", "?")}')
    return '\n'.join(lines)


def available_traces(directory):
    """已采集的 trace RVA 集合。"""
    trace_dir = Path(directory) / 'traces'
    if not trace_dir.exists():
        return set()
    return {int(path.stem, 16) for path in trace_dir.glob('*.json')}
