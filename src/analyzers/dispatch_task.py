"""Dispatch 站点的 agent 解析任务：检测逻辑按目标动态生成，工具只做验证。

快速通道（dispatch.extract）解不了的站点（混淆/计算型分发）交给 codex：
它针对当前目标编写并运行提取代码（可用 Ghidra headless、rizin 或自写
Python），声明的候选表必须经 dispatch.validate_candidate 从 original.so
重解码核对落点才进工件。不把目标特定模式积累进工具代码。
"""

import time
from pathlib import Path

from agents import run_blocking
from rehost.storage import identifier
from utils.prompt import render_prompt
from utils.records import read_json, write_json

from .dispatch import extract, merge, validate_candidate

WORKFLOWS = Path(__file__).parent / 'workflows/dispatch'


def resolve(directory, function, *, rounds=2, timeout=900, cancelled=lambda: False):
    """推进未解析站点：agent 生成候选 → 工具验证 → 合并进 tables.json。"""
    directory = Path(directory)
    artifact_file = directory / 'dispatch/tables.json'
    artifact = read_json(artifact_file) if artifact_file.exists() else extract(directory, function)
    task = directory / 'dispatch' / ('task-' + identifier())
    summary = {'task': task.name, 'rounds': [], 'validated': 0, 'rejected': 0}
    for attempt in range(rounds):
        unresolved = [site['rva'] for site in artifact['sites'] if not site['resolved']]
        if not unresolved:
            break
        current = task / f'round-{attempt:04d}'
        current.mkdir(parents=True, exist_ok=True)
        prompt = (WORKFLOWS / 'WORKFLOW.md').read_text(encoding='utf-8') + render_prompt(
            WORKFLOWS / 'TASK.md', FUNCTION=function['rva'],
            END=function['rva'] + function['instructions'] * 4,
            SITES=''.join(f'- {rva:#x}\n' for rva in unresolved),
            TASK_DIR=current, ARTIFACT=artifact_file, BINARY=directory / 'binary/original.so')
        (current / 'prompt.md').write_text(prompt, encoding='utf-8')
        execution = run_blocking(root=directory / 'agents', directory=current,
                                 cwd=directory, prompt=prompt, timeout=timeout,
                                 cancelled=cancelled)
        report = {'round': attempt, 'execution': {key: execution.get(key)
                                                  for key in ('status', 'exit_code', 'error')}}
        candidates_file = current / 'candidates.json'
        if candidates_file.is_file():
            tables = []
            for candidate in read_json(candidates_file):
                try:
                    tables.append(validate_candidate(directory, function, unresolved, candidate))
                except ValueError as error:
                    summary['rejected'] += 1
                    report.setdefault('rejected', []).append(str(error))
            artifact, fresh = merge(artifact, tables)
            summary['validated'] += len(tables)
            report['validated'] = len(tables)
            report['newly_resolved'] = fresh
            write_json(artifact_file, artifact)
        summary['rounds'].append(report)
        # 无新解析的轮次不继续烧模型。
        if not report.get('newly_resolved'):
            break
    summary['unresolved'] = [site['rva'] for site in artifact['sites'] if not site['resolved']]
    summary['finished_at'] = time.time()
    return {'artifact': artifact, 'summary': summary}
