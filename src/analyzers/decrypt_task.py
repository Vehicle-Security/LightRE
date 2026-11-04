"""解密层探测（V0.4 D6）：入口字节码 → VM 取指字节流 是否恒等。

探测-条件设计：无加密样本结论为恒等映射后跳过（不预设 XOR/单密钥）。
agent 负责调查（静态数据流 + 业务 harness 内 hook 采样），工具只验证
产出 schema 与证据非空——"是否加密"的结论本身无法确定性验证，依据
由 agent 附带、留给后续差分证实或推翻（probe.json 是假设不是证明）。
"""

import time
from pathlib import Path

from agents import run_blocking
from rehost.storage import identifier
from utils.prompt import render_prompt
from utils.records import read_json, write_json

WORKFLOWS = Path(__file__).parent / 'workflows/decrypt'
FIELDS = ('encrypted', 'evidence', 'transform_candidates', 'notes')


def probe(directory, *, materials=(), timeout=900, cancelled=lambda: False):
    """执行一次探测并写入 <分析目录>/decrypt/probe.json（含证据与置信说明）。"""
    directory = Path(directory)
    task = directory / 'decrypt' / ('probe-' + identifier())
    task.mkdir(parents=True)
    from lightre.workspace import WorkspaceReader
    reader = WorkspaceReader(directory)
    entry = min(reader.catalog()['functions'], key=lambda fn: fn['rva'])
    prompt = (WORKFLOWS / 'WORKFLOW.md').read_text(encoding='utf-8') + render_prompt(
        WORKFLOWS / 'TASK.md', BINARY=directory / 'binary/original.so',
        CATALOG=reader.catalog(), HARNESS=directory.parent / 'harnesses',
        TASK_DIR=task, MATERIALS=''.join(f'- {path}\n' for path in materials))
    (task / 'prompt.md').write_text(prompt, encoding='utf-8')
    result = {'task': task.name, 'at': time.time()}
    try:
        execution = run_blocking(root=directory / 'agents', directory=task,
                                 cwd=directory, prompt=prompt, timeout=timeout,
                                 cancelled=cancelled)
        result['execution'] = {key: execution.get(key)
                               for key in ('status', 'exit_code', 'error')}
        conclusion_file = task / 'probe.json'
        if conclusion_file.is_file():
            conclusion = read_json(conclusion_file)
            missing = [field for field in FIELDS if field not in conclusion]
            if missing:
                result['error'] = f'结论缺少字段：{missing}'
            elif not isinstance(conclusion['evidence'], list) or not conclusion['evidence']:
                result['error'] = 'evidence 必须是非空证据列表'
            elif not isinstance(conclusion['encrypted'], bool):
                result['error'] = 'encrypted 必须是布尔结论（不确定时 false 并说明）'
            else:
                result['conclusion'] = conclusion
                write_json(directory / 'decrypt' / 'probe.json',
                           {**conclusion, 'task': task.name, 'at': result['at']})
        else:
            result['error'] = '探测未产出 probe.json'
    except Exception as error:  # 探测失败不阻塞主线：M0.5 允许重试
        result['error'] = str(error)
    return result
