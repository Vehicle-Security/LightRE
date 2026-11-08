"""自主还原循环：持续推进 minilua（或任意目标）的函数级还原直到覆盖率饱和。

循环：
  1. 选下一批待恢复函数（assembly 模式，不依赖 Ghidra 伪代码）
  2. 提交 Recovery 任务，等待完成
  3. 差分验证（continue_differential，functions=wave_size）
  4. matched → 扩大 wave；build_failed/mismatch → 等回流 Recovery 修复
  5. 直到覆盖率 >= target 或连续 N 轮无新增停机
"""

import time
import logging
from pathlib import Path

from lightre.workspace import WorkspaceReader
from .queue import resume as resume_recovery, snapshot as recovery_snapshot
from .jobs import start_task
from .candidates import candidate_rvas
from differential import continue_differential
from utils.records import write_json

logger = logging.getLogger(__name__)


def run(directory, *, wave_size=30, target_coverage=0.95, max_stall_rounds=3,
        timeout=1800, log_path=None, cancelled=lambda: False):
    """运行自主还原循环，返回最终统计。"""
    directory = Path(directory)
    reader = WorkspaceReader(directory)
    history = []
    stall_rounds = 0
    wave = wave_size

    if log_path:
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)

    def checkpoint(phase, **extra):
        fns = reader.catalog()['functions']
        done = candidate_rvas(reader, optimized_only=True)
        entry = {'phase': phase, 'at': time.time(),
                 'recovered': len(done), 'total': len(fns),
                 'coverage': len(done) / len(fns) if fns else 1.0, **extra}
        history.append(entry)
        logger.info(f'[{phase}] {len(done)}/{len(fns)} ({entry["coverage"]:.1%}) {extra}')
        if log_path:
            write_json(log_path, {'history': history})
        return entry

    checkpoint('start')
    round_num = 0

    while not cancelled():
        round_num += 1
        fns = reader.catalog()['functions']
        done = candidate_rvas(reader, optimized_only=True)
        coverage = len(done) / len(fns) if fns else 1.0

        if coverage >= target_coverage:
            logger.info(f'目标覆盖率达成: {coverage:.1%}')
            break

        # Step 1: 选未恢复函数提交 assembly 恢复
        pending_rvas = [f['rva'] for f in fns if f['rva'] not in done
                        and f['instructions'] <= 500]
        if not pending_rvas:
            logger.info('所有可恢复函数已处理')
            break

        batch = pending_rvas[:wave]
        resume_recovery(reader)
        task = start_task(reader, rvas=batch, input_mode='assembly')
        logger.info(f'Round {round_num}: 提交 {len(batch)} 函数恢复 (task={task["id"][:16]})')
        checkpoint('recovery_submitted', batch=len(batch), task=task['id'][:16])

        # 等待恢复完成
        while not cancelled():
            active = [j for j in recovery_snapshot(reader) if j['status'] in ('queued','running')]
            if not active:
                break
            time.sleep(20)

        j = next((x for x in recovery_snapshot(reader) if x['id'] == task['id']), {})
        checkpoint('recovery_done', changed=j.get('changed', 0), unresolved=len(j.get('unresolved', {})))

        # Step 2: 差分验证
        diff_result = continue_differential(reader, functions=wave, timeout=timeout)
        checkpoint('differential', status=diff_result.get('status'))

        # Step 3: 根据差分结果决定下一步
        if diff_result.get('status') == 'matched':
            stall_rounds = 0
            wave = min(wave + 20, 150)  # 每轮 matched 就扩大 wave
            logger.info(f'matched！wave 扩大至 {wave}')

        elif diff_result.get('status') in ('build_failed', 'mismatch'):
            # 反例已自动回流 Recovery，等修复
            recovery_task = diff_result.get('recovery_task')
            if recovery_task:
                while not cancelled():
                    active = [j for j in recovery_snapshot(reader)
                              if j['status'] in ('queued','running')]
                    if not active:
                        break
                    time.sleep(20)
            stall_rounds += 1

        elif diff_result.get('status') == 'stalled':
            stall_rounds += 1
            logger.warning(f'差分停滞 ({stall_rounds}/{max_stall_rounds})')

        if stall_rounds >= max_stall_rounds:
            logger.warning(f'连续 {stall_rounds} 轮无新增，停机')
            break

    return checkpoint('finished')
