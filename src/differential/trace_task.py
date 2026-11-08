"""Trace 采集任务：agent 在差分 harness 复本里加 unidbg hook，采集目标函数的
执行 trace，保存到 workspace 供 Recovery 使用（input_mode=trace 的数据源）。

不修改已验收的 harness 工程——agent 在任务目录的复本里加 hook。
"""

import time
import shutil
from pathlib import Path

from agents import run_blocking
from rehost.storage import identifier
from utils.prompt import render_prompt
from utils.records import read_json, write_json

from .trace import save_trace, TRACE_FIELDS

WORKFLOWS = Path(__file__).parent / 'workflows/trace'
TRACE_RECORDER_SOURCE = WORKFLOWS / 'src/lightre/support/TraceRecorder.java'


def collect(directory, rvas, *, harness=None, timeout=900, cancelled=lambda: False):
    """采集目标函数的执行 trace；返回 {rva: trace} 的结果摘要。"""
    directory = Path(directory)
    task = directory / 'traces' / ('task-' + identifier())
    task.mkdir(parents=True)
    if harness is None:
        diff = directory.parent / (directory.name + '-diff')
        assoc = read_json(diff / 'harness.json') if (diff / 'harness.json').exists() else {}
        harness = assoc.get('path', diff / 'harness')
    recorder = task / 'TraceRecorder.java'
    if TRACE_RECORDER_SOURCE.is_file():
        shutil.copyfile(TRACE_RECORDER_SOURCE, recorder)
    prompt = (WORKFLOWS / 'WORKFLOW.md').read_text(encoding='utf-8') + render_prompt(
        WORKFLOWS / 'TASK.md', RVAS=''.join(f'- {rva:#x}\n' for rva in rvas),
        BINARY=directory / 'binary/original.so', HARNESS=harness, TASK_DIR=task,
        TRACE_RECORDER=recorder)
    (task / 'prompt.md').write_text(prompt, encoding='utf-8')
    result = {'task': task.name, 'at': time.time(), 'collected': 0, 'rejected': 0}
    try:
        execution = run_blocking(root=directory / 'agents', directory=task,
                                 cwd=Path(harness) if Path(harness).is_dir() else directory,
                                 prompt=prompt, timeout=timeout, cancelled=cancelled)
        result['execution'] = {key: execution.get(key)
                               for key in ('status', 'exit_code', 'error')}
        traces_file = task / 'traces.json'
        if traces_file.is_file():
            traces = read_json(traces_file)
            for rva_str, trace in traces.items():
                rva = int(rva_str)
                trace.setdefault('rva', f'{rva:#x}')
                try:
                    save_trace(directory, rva, trace)
                    result['collected'] += 1
                except ValueError as error:
                    result['rejected'] += 1
                    result.setdefault('errors', []).append(f'{rva:#x}: {error}')
        else:
            result['error'] = '未产出 traces.json'
    except Exception as error:
        result['error'] = str(error)
    return result
