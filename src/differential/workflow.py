"""Differential 编排：rehost 终态门禁 → 差分目录准备 → candidate 构建 →
差分 harness（创建与 harness 侧修复复用 rehost 轮次）→ 验证比对 →
反例写入函数 knowledge 并定向回流 Recovery。

执行、快照、锁与任务模型全部复用 rehost；本模块只做编排与判定。
状态由差分目录的 differential.json 承载，服务重启后从磁盘还原。
"""

import hashlib
import importlib.util
import json
import shutil
import time
from pathlib import Path

from recovery.knowledge import read_knowledge, save_knowledge_batch
from recovery.jobs import start_task as start_recovery
from recovery.queue import snapshot as recovery_snapshot
from rehost import workflow as rehost_workflow
from rehost.runner import check as verify_harness
from rehost.storage import identifier
from utils.records import digest, read_json, write_json

from .candidate import build_candidate
from .functions import default_args, module_functions, select, symbols_for

WORKFLOWS = Path(__file__).parent / 'workflows/unidbg'
WORKFLOW = WORKFLOWS / 'WORKFLOW.md'
MAIN_CLASS = 'lightre.DifferHarness'
REHOST_TERMINAL = ('observed', 'complete')
EMPTY_SHA = hashlib.sha256(b'').hexdigest()
# 跨轮保留的熔断依据：等待 Recovery 时不能丢。
CARRIED = ('failure_signature', 'mismatch_signature', 'counterexample', 'recovery_task')


def differential_directory(analysis):
    """差分目录：workspace 根下与分析目录平行的 <sample>-<sha>-diff。"""
    analysis = Path(analysis)
    return analysis.parent / (analysis.name + '-diff')


def rehost_status(analysis):
    """业务 harness 关联的最新任务状态；差分第一站是看清它是否结束。"""
    association = Path(analysis) / 'harness.json'
    if not association.exists():
        return {'status': 'absent', 'stopped_reason': '尚无业务 harness 关联'}
    config = read_json(association)
    tasks = []
    for path in (Path(analysis) / 'tasks').glob('*/state.json'):
        state = read_json(path)
        if state.get('mode') != 'harness':
            continue
        contract = path.parent / 'contract.json'
        if not contract.is_file() or read_json(contract).get('harness') != config.get('path'):
            continue
        tasks.append(state)
    if not tasks:
        return {'status': 'absent', 'stopped_reason': '关联 harness 没有可恢复任务'}
    return max(tasks, key=lambda state: state['created_at'])


def status(analysis):
    """只读进展（API/UI 用）：编排状态 + rehost 门禁 + 差分目录位置。"""
    analysis = Path(analysis)
    diff = differential_directory(analysis)
    if (diff / 'differential.json').exists():
        state = read_json(diff / 'differential.json')
    else:
        state = {'status': 'waiting_rehost', 'reason': '差分目录尚未创建'}
    state['rehost'] = {key: rehost_status(analysis).get(key) for key in ('id', 'status', 'stopped_reason')}
    state['differential_directory'] = str(diff)
    return state


def _publish(diff, state):
    diff.mkdir(parents=True, exist_ok=True)
    state['updated_at'] = time.time()
    write_json(diff / 'differential.json', state)
    return state


def _recovery_busy(reader):
    return any(job['status'] in ('queued', 'running') for job in recovery_snapshot(reader))


def _prepare(analysis, diff):
    """建差分目录：SO 与目录身份用分析目录副本，内容必须始终一致。"""
    diff.mkdir(parents=True, exist_ok=True)
    if not (diff / 'index.sqlite').exists():
        shutil.copyfile(analysis / 'index.sqlite', diff / 'index.sqlite')
    original = diff / 'binary/original.so'
    if not original.exists():
        original.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(analysis / 'binary/original.so', original)
    if digest(original) != digest(analysis / 'binary/original.so'):
        raise RuntimeError('差分目录的原始 SO 与分析目录不一致；请重建差分目录')


def _selected(reader, functions):
    """选差分函数并与 source/src 当前定义名对上；符号缺失如实报告。"""
    rows = select(reader.catalog(), limit=functions)
    symbols = symbols_for(module_functions(reader.directory), [row['rva'] for row in rows])
    return [{'rva': row['rva'], 'symbol': symbols.get(row['rva'])} for row in rows]


def _case_rows(selected):
    return [{'id': f'fn-{row["rva"]:#x}', 'input_sha256': EMPTY_SHA,
             'request': {'rva': f'{row["rva"]:#x}', 'args': default_args()}}
            for row in selected]


def _cases_file(diff, selected):
    """差分契约用例（任务创建时固定；函数集是编排方的确定性输入）。"""
    path = diff / 'cases.json'
    if not path.exists():
        write_json(path, _case_rows(selected))
    return path


def _grow_cases(diff, selected):
    """wave 扩容：函数集变大时写新用例文件（契约不可变，只能换新关联）。

    DifferHarness 是通用运行器（rva 来自 request），agent 不需要为更大的
    函数集重写 harness；返回 (新用例路径, 是否扩容)。
    """
    rows = _case_rows(selected)
    path = diff / 'cases.json'
    if not path.exists() or read_json(path) == rows:
        return path, False
    path = diff / f'cases-{len(rows):04d}.json'
    write_json(path, rows)
    return path, True


def _bounded_failures(analysis, failures, selected):
    """反例回流有界：只回灌选中函数所在模块的归因反例，不展开成全量还原。

    模块是编译单元——选中函数要进 candidate，它所在模块必须整体编译通过；
    其他模块的失败留给后续函数集扩张时再处理。
    """
    wanted = {row['rva'] for row in selected}
    modules = {module['module'] for module in module_functions(analysis)
               if any(wanted.intersection(function['rvas']) for function in module['functions'])}
    return [failure for failure in failures if failure['module'] in modules]


def _cases_file(diff, selected):
    """差分契约用例（任务创建时固定；函数集是编排方的确定性输入）。"""
    path = diff / 'cases.json'
    if not path.exists():
        write_json(path, [{'id': f'fn-{row["rva"]:#x}', 'input_sha256': EMPTY_SHA,
                           'request': {'rva': f'{row["rva"]:#x}', 'args': default_args()}}
                          for row in selected])
    return path


def _counterexample(diff, name, payload):
    directory = diff / 'counterexamples'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    write_json(path, payload)
    return path


def _failure_signature(failures):
    """失败签名（模块+RVA+错误原文）：连续两轮相同说明反例未推进，应熔断。"""
    payload = [(item['module'], item['rvas'], item.get('excerpt')) for item in failures]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _mismatch_signature(mismatches):
    """比对反例签名（RVA+两侧观察）：修复后两侧行为原样不变，说明回流没有推进。"""
    payload = sorted(json.dumps([row.get('rva'), row.get('original'), row.get('candidate')],
                                sort_keys=True, default=str) for row in mismatches)
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


def _feed_recovery(reader, evidence_id, rvas, detail):
    """反例进函数 knowledge（随任意后续任务进 prompt），再提交定向重分析。

    detail 为字符串时所有函数同文；为 {rva: 文本} 时逐函数携带（如各自的
    编译错误原文——Recovery agent 未必能读差分目录里的证据文件）。
    """
    updates = {}
    for rva in rvas:
        notes = read_knowledge(reader, rva)
        marker = f'### 差分反例（{evidence_id}）'
        if marker in notes:
            continue
        text = detail.get(rva, '') if isinstance(detail, dict) else detail
        updates[rva] = f'{notes}\n\n{marker}\n{text}'
    save_knowledge_batch(reader, updates)
    return start_recovery(reader, rvas=sorted(rvas))


def _checker():
    """固定验收方 checker.py（标准库实现，不随包导入）：分类时按它重算语义。"""
    spec = importlib.util.spec_from_file_location('lightre_differential_checker',
                                                  WORKFLOWS / 'checker.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _classify(report):
    """验证结果二分：harness 侧问题（走 rehost 修复轮次）或 candidate 反例（回流）。

    harness 自报的 match 只是声明：自报一致但 checker 拒绝的运行，按 checker
    的语义重算找出真正不一致的行；一侧没有真实执行属于 harness 侧问题；
    其余拒绝原因（如 candidate 身份不符）也归 harness 侧，不能落进无人处理的 error。
    """
    checker = None
    problems, mismatches = [], []
    for item in report.get('runs') or []:
        observation = item.get('observation')
        if not isinstance(observation, dict):
            problems.append({'case': item.get('case'), 'status': item.get('status'),
                             'error': item.get('error')})
            continue
        if observation.get('missing_environment'):
            problems.append({'case': item.get('case'), 'status': 'missing_environment',
                             'gaps': observation['missing_environment']})
            continue
        rows = [row for row in observation.get('differential') or [] if isinstance(row, dict)]
        claimed = [row for row in rows if row.get('match') is not True]
        if claimed:
            mismatches.extend(claimed)
            continue
        if not item.get('differences'):
            continue
        checker = checker or _checker()
        recomputed = []
        for row in rows:
            unexecuted = [*checker._executed(row.get('original')), *checker._executed(row.get('candidate'))]
            if unexecuted:
                problems.append({'case': item.get('case'), 'status': 'not_executed',
                                 'rva': row.get('rva'), 'differences': unexecuted})
                continue
            differences = checker._semantic_differences(row.get('rva'), row.get('original'),
                                                        row.get('candidate'))
            if differences:
                recomputed.append({**row, 'checker_differences': differences})
        mismatches.extend(recomputed)
        if not recomputed and not any(problem.get('case') == item.get('case') for problem in problems):
            problems.append({'case': item.get('case'), 'status': item.get('status'),
                             'differences': item['differences'][:5]})
    return problems, mismatches


def _latest_task(diff):
    """差分 harness 关联的最新任务目录（恢复用）。"""
    config = read_json(diff / 'harness.json')
    tasks = [path.parent for path in (diff / 'tasks').glob('*/state.json')
             if read_json(path).get('mode') == 'harness']
    if not tasks:
        raise RuntimeError('差分 harness 没有可恢复任务')
    return max(tasks, key=lambda path: read_json(path / 'state.json')['created_at'])


def _matched(diff, state, verification):
    return _publish(diff, {**state, 'status': 'matched',
                           'reason': '当前函数集双侧一致且环境缺口清零；结论只对该函数集成立',
                           'verification': str(verification)})


def _feed_and_publish(diff, state, kind, evidence_id, rvas, payload, reader, detail, **extra):
    path = _counterexample(diff, f'{evidence_id}.json', payload)
    task = _feed_recovery(reader, evidence_id, rvas, f'{detail}\n证据：{path}') if rvas else None
    return _publish(diff, {**state, 'status': kind,
                           'reason': detail, 'counterexample': str(path),
                           'recovery_task': (task or {}).get('id'), **extra})


def continue_differential(reader, *, functions=3, agent_rounds=2, timeout=1800,
                          cancelled=lambda: False):
    """单次推进：门禁→构建→（必要时）harness 轮次→比对→回流。可反复调用。

    functions 控制 wave 规模（差分函数集前 N 个）；扩大时同 harness 换新
    用例集重关联（契约不可变），agent 不重写通用 harness。恢复本身并行由
    Recovery 队列负责（LIGHTRE_CODEX_WORKERS），这里只管逐 wave 推进。
    """
    analysis = Path(reader.directory)
    diff = differential_directory(analysis)
    gate = rehost_status(analysis)
    if gate.get('status') not in REHOST_TERMINAL:
        return _publish(diff, {'status': 'waiting_rehost',
                               'reason': f'业务 rehost 状态为 {gate.get("status")}，差分等待 observed/complete',
                               'rehost': {key: gate.get(key) for key in ('id', 'status', 'stopped_reason')}})
    if _recovery_busy(reader):
        # 等待期间保留上一轮的熔断签名和反例，否则 Recovery 修完后同样的
        # 失败会被当作新失败再次回流，熔断永远不触发。
        previous = read_json(diff / 'differential.json') if (diff / 'differential.json').exists() else {}
        return _publish(diff, {'status': 'waiting_recovery',
                               'reason': '反例已回流 Recovery，等待其空闲后重建 candidate 再比对',
                               **{key: previous[key] for key in CARRIED if key in previous}})
    _prepare(analysis, diff)
    # 先取上一轮状态再发布 preparing，否则失败签名会被覆盖、熔断失效。
    previous = read_json(diff / 'differential.json') if (diff / 'differential.json').exists() else {}
    state = {'status': 'preparing', 'rehost': {key: gate.get(key) for key in ('id', 'status')}}
    _publish(diff, state)

    selected = _selected(reader, functions)
    built = build_candidate(analysis, diff, selected=selected, timeout=timeout, cancelled=cancelled)
    state['candidate'] = {'build': built['manifest']['id'], 'at': built['manifest']['at'],
                          'failures': len(built['failures'])}
    if not built['ok']:
        failures = _bounded_failures(analysis, built['failures'], selected)
        rvas = sorted({rva for failure in failures for rva in failure['rvas']}) or \
               [row['rva'] for row in selected]
        signature = _failure_signature(failures)
        if signature == previous.get('failure_signature'):
            return _publish(diff, {**state, 'status': 'stalled',
                                   'reason': '连续两轮同样的编译错误，反例未推进；停止自动回流，'
                                             '等待人工介入或新的反馈来源',
                                   'counterexample': previous.get('counterexample')})
        path = _counterexample(diff, f"build-{built['manifest']['id']}.json",
                               {'kind': 'build', 'at': time.time(), 'build': str(built['build']),
                                'failures': failures})
        excerpt = {int(rva, 16): lines for failure in failures
                   for rva, lines in (failure.get('excerpt') or {}).items()}
        guidance = ('candidate 构建失败（clang --target=aarch64-linux-gnu -std=gnu11）。'
                    '请修正使其可编译并保持反编译语义：缺失类型自行声明，未定义的外部'
                    '符号按导入声明，自己引入的辅助符号必须给出定义；以错误原文为准，'
                    '不得改变函数行为。')
        detail = {rva: guidance + (f'\n该函数相关编译错误原文：\n'
                                   + '\n'.join(f'- {line}' for line in excerpt[rva])
                                   if excerpt.get(rva) else '') + f'\n证据：{path}'
                  for rva in rvas}
        task = _feed_recovery(reader, f"build-{built['manifest']['id']}", rvas, detail)
        return _publish(diff, {**state, 'status': 'build_failed',
                               'reason': guidance.split('。')[0] + '；错误原文已进函数 knowledge',
                               'counterexample': str(path),
                               'recovery_task': (task or {}).get('id'),
                               'failure_signature': signature})

    report = None
    if (diff / 'harness.json').exists():
        cases, grew = _grow_cases(diff, selected)
        if grew:
            # wave 扩容：契约不可变 → 新用例文件 + 同一通用 harness 重关联 + 新任务。
            # 旧关联按哈希备份留档；candidate/workflow 等关联字段原样保留。
            from rehost.contract import configure as configure_contract
            config = read_json(diff / 'harness.json')
            shutil.copyfile(diff / 'harness.json',
                            diff / f'harness.wave-{len(selected):04d}.json')
            (diff / 'harness.json').unlink()
            configure_contract(diff, harness=config['path'], cases_file=cases,
                               main_class=config['parameters']['main_class'],
                               checker=diff / 'checker.py', verification='expected')
            replaced = read_json(diff / 'harness.json')
            replaced['candidate'] = config.get('candidate')
            replaced['workflow'] = config.get('workflow')
            write_json(diff / 'harness.json', replaced)
            task_state = rehost_workflow.run_task(
                diff, description='wave 扩容验证：更大的固定函数集，同一通用 harness',
                workflow=WORKFLOW, max_rounds=agent_rounds, timeout=timeout,
                cancelled=cancelled)
            if task_state.get('status') == 'complete':
                return _matched(diff, state, task_state['latest_verification'])
            if task_state.get('latest_verification'):
                report = read_json(task_state['latest_verification'])
            problems, mismatches = _classify(report or {})
        else:
            report = verify_harness(diff, timeout=timeout, cancelled=cancelled)
            problems, mismatches = _classify(report)
            if problems and not mismatches:
                # harness 侧问题：交给 agent 修复轮次，然后以其终态验证为准。
                task_state = rehost_workflow.resume(diff, _latest_task(diff), max_rounds=agent_rounds,
                                                    timeout=timeout, cancelled=cancelled)
                if task_state.get('status') == 'complete':
                    return _matched(diff, state, task_state['latest_verification'])
                if task_state.get('latest_verification'):
                    report = read_json(task_state['latest_verification'])
                problems, mismatches = _classify(report)
    else:
        checker = diff / 'checker.py'
        if not checker.exists():
            shutil.copyfile(WORKFLOWS / 'checker.py', checker)
        task_state = rehost_workflow.start(
            diff, cases_file=_cases_file(diff, selected), checker=checker,
            workflow=WORKFLOW, main_class=MAIN_CLASS, candidate=diff / 'candidates/current.so',
            template_vars={'CASES': _cases_file(diff, selected),
                           'CANDIDATE': diff / 'candidates/current.so',
                           'SOURCES': analysis / 'source/src'},
            max_rounds=agent_rounds, timeout=timeout, cancelled=cancelled)
        if task_state.get('status') == 'complete':
            return _matched(diff, state, task_state['latest_verification'])
        if task_state.get('latest_verification'):
            report = read_json(task_state['latest_verification'])
        problems, mismatches = _classify(report or {})

    if mismatches:
        signature = _mismatch_signature(mismatches)
        if signature == previous.get('mismatch_signature'):
            return _publish(diff, {**state, 'status': 'stalled',
                                   'reason': '连续两轮同样的比对反例，两侧行为未变；停止自动回流，'
                                             '等待人工介入或新的反馈来源',
                                   'counterexample': previous.get('counterexample')})
        rvas = sorted({int(row['rva'], 16) for row in mismatches
                       if isinstance(row.get('rva'), str) and row['rva'].startswith('0x')})
        evidence = identifier()
        return _feed_and_publish(
            diff, state, 'mismatch', f'diff-{evidence}', rvas,
            {'kind': 'mismatch', 'at': time.time(), 'rows': mismatches,
             'verification': str((report or {}).get('run') or '')},
            reader, '差分比对不一致：同一输入下原始 SO 与 candidate 输出有别',
            mismatch_signature=signature)
    if report is not None and report.get('passed'):
        return _matched(diff, state, report.get('run') or '')
    return _publish(diff, {**state, 'status': 'error',
                           'reason': '差分 harness 未就绪或环境问题未修复，问题清单见 verification',
                           'problems': problems[:5],
                           'verification': str((report or {}).get('run') or '')})
