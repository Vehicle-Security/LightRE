"""执行 trace 采集与格式化：给 Recovery 提供真实行为证据。

不修改已验收的业务 harness——trace 由差分 harness 的状态注入模式（B）
采集：对目标 RVA 注入入口状态 → 执行 → 记录寄存器/内存/调用轨迹。
产出的 trace 写入 workspace，作为 Recovery 的第三种输入（input_mode=trace），
与汇编一起给 LLM 翻译，不再依赖 Ghidra 伪代码或全量批量恢复。
"""

import json
import time
from pathlib import Path

from utils.records import read_json, write_json

TRACE_FIELDS = ('rva', 'entry_registers', 'exit_registers', 'memory_accesses',
                'call_targets', 'instructions_executed', 'crash')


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


def format_trace_for_prompt(trace):
    """把 trace 格式化成 prompt 友好的文本块。

    给 LLM 的是"这个函数实际做了什么"的证据：入口寄存器、出口寄存器、
    内存访问、调用目标、执行指令数。不是逐指令 trace（太长），而是
    I/O 级摘要——足够让模型从"猜语义"变成"翻译行为"。
    """
    lines = []
    rva = trace.get('rva', '?')
    lines.append(f'### 执行 trace（RVA {rva}）')
    entry = trace.get('entry_registers', {})
    if entry:
        regs = ', '.join(f'{k}={v}' for k, v in sorted(entry.items())[:12])
        lines.append(f'入口寄存器：{regs}')
    exit_regs = trace.get('exit_registers', {})
    if exit_regs:
        regs = ', '.join(f'{k}={v}' for k, v in sorted(exit_regs.items())[:12])
        lines.append(f'出口寄存器：{regs}')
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
