"""Differential closed loop: mapping, checker, candidate build, orchestration gates."""

import hashlib
import shutil
import sqlite3
import importlib.util
import os
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from differential import workflow as differential
from differential.candidate import build_candidate
from differential.functions import attribute_lines, default_args, module_functions, select, symbols_for
from recovery.markers import begin, end
from utils.records import read_json, write_json

GOOD = (begin({'v': 1, 'id': 'f00007720', 'origins': ['0x7720']}) + '\n'
        'long fcn_00007720(long *values, long count) {\n  return values[0] + count;\n}\n\n'
        + end('f00007720') + '\n')
OTHER = (begin({'v': 1, 'id': 'f00007740', 'origins': ['0x7740']}) + '\n'
         'long fcn_00007740(long value) {\n  return value * 3;\n}\n\n'
         + end('f00007740') + '\n')


class FunctionMappingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.analysis = Path(temporary.name) / 'sample-sha'
        (self.analysis / 'source/src').mkdir(parents=True)
        (self.analysis / 'source/src/text.c').write_text(GOOD, encoding='utf-8')

    def test_select_filters_small_internal_functions(self):
        catalog = {'functions': [
            {'rva': 1, 'name': '_INIT_0', 'instructions': 9},
            {'rva': 2, 'name': 'fcn_tiny', 'instructions': 2},
            {'rva': 3, 'name': 'fcn_good', 'instructions': 40},
            {'rva': 4, 'name': 'fcn_huge', 'instructions': 4000},
            {'rva': 5, 'name': 'fcn_ok2', 'instructions': 60},
        ]}
        self.assertEqual([row['rva'] for row in select(catalog, limit=3)], [3, 5])
        args = default_args()
        self.assertEqual([arg['kind'] for arg in args],
                         ['int', 'int', 'scratch', 'scratch', 'scratch', 'scratch'])

    def test_module_functions_map_symbols_and_lines(self):
        broken = (begin({'v': 1, 'id': 'f00007730', 'origins': ['0x7730']}) + '\n'
                  'long fcn_00007730(void) {\n  return BROKEN_HERE;\n}\n\n'
                  + end('f00007730') + '\n')
        path = self.analysis / 'source/src/text.c'
        path.write_text(GOOD + broken, encoding='utf-8')
        modules = module_functions(self.analysis)
        self.assertEqual([module['module'] for module in modules], ['text.c'])
        functions = modules[0]['functions']
        self.assertEqual([function['symbol'] for function in functions],
                         ['fcn_00007720', 'fcn_00007730'])
        broken_line = path.read_text(encoding='utf-8').splitlines().index('  return BROKEN_HERE;') + 1
        self.assertEqual(attribute_lines(modules[0], [broken_line]), {0x7730})
        self.assertEqual(symbols_for(modules, [0x7720]), {0x7720: 'fcn_00007720'})


class CheckerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            'diff_checker', Path(differential.WORKFLOWS) / 'checker.py')
        cls.checker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.checker)

    @staticmethod
    def sha(path):
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()

    def observation(self, rows=None, gaps=None, **extra):
        return {'status': 'returned', 'entry': 'entry',
                'differential': [{'rva': '0x7720',
                                  'original': {'return': 1, 'instructions': 5},
                                  'candidate': {'return': 1, 'instructions': 4},
                                  'match': True, **row} for row in (rows or [{}])],
                'missing_environment': gaps or [], **extra}

    def test_normalize_validates_case_shape_and_materializes_input(self):
        normalized, data, _ = self.checker.normalize(
            {'rva': '0x76e0', 'args': [{'kind': 'int', 'value': 1}, {'kind': 'scratch', 'size': 8}],
             'input_hex': '00ff'})
        self.assertEqual(data, b'\x00\xff')
        self.assertEqual(normalized['input_file'], 'input.bin')
        self.assertEqual(len(normalized['input_sha256']), 64)
        for bad in ({'rva': '76e0'}, {'rva': '0x1', 'args': [{'kind': 'ptr'}]},
                    {'rva': '0x1', 'args': [{'kind': 'int', 'value': -1}]},
                    {'rva': '0x1', 'args': [{'kind': 'scratch', 'size': 0}]},
                    {'rva': '0x1', 'args': [None]}, {'args': []}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.checker.normalize(bad)

    def test_validate_requires_real_execution_match_and_candidate_identity(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'candidate.so').write_bytes(b'candidate')
            good = self.observation(candidate_sha256=self.sha(root / 'candidate.so'))
            self.assertEqual(self.checker.validate(good, root), [])
            cases = {
                'mismatch': self.observation(candidate_sha256=self.sha(root / 'candidate.so'),
                                             rows=[{'match': False}]),
                'no differential': {'status': 'returned'},
                'environment': self.observation(gaps=['libc: foo'],
                                                candidate_sha256=self.sha(root / 'candidate.so')),
                'fake execution': self.observation(rows=[{'candidate': {'return': 1, 'instructions': 0}}],
                                                   candidate_sha256=self.sha(root / 'candidate.so')),
                'candidate swap': self.observation(candidate_sha256='0' * 64),
            }
            for name, observation in cases.items():
                with self.subTest(case=name):
                    self.assertTrue(self.checker.validate(observation, root))
            crash = self.observation(candidate_sha256=self.sha(root / 'candidate.so'),
                                     rows=[{'original': {'crash': 'pc 0x1000'},
                                            'candidate': {'crash': 'pc 0x1000'}, 'match': True}])
            self.assertEqual(self.checker.validate(crash, root), [])


class CandidateBuildTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.analysis = self.root / 'sample-sha'
        (self.analysis / 'source/src').mkdir(parents=True)
        (self.analysis / 'source/src/text.c').write_text(GOOD, encoding='utf-8')
        (self.analysis / 'source/src/other.c').write_text(OTHER, encoding='utf-8')
        self.diff = self.root / 'sample-sha-diff'
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.tool('clang', '''
import sys
from pathlib import Path
args = sys.argv[1:]
if '-shared' in args:
    Path('candidate.so').write_bytes(b'candidate-lib')
    sys.exit(0)
out = Path(args[args.index('-o') + 1]); name = args[-1]
text = Path(name).read_text()
if 'BROKEN' in text:
    line = [index + 1 for index, line in enumerate(text.splitlines()) if 'BROKEN' in line][0]
    sys.stderr.write(f'{name}:{line}:3: error: use of undeclared identifier BROKEN\\n')
    sys.exit(1)
out.write_bytes(b'object')
''')
        self.tool('readelf', '''
import sys
from pathlib import Path
target = Path(sys.argv[-1])
assert target.is_file(), f'readelf: target missing: {target}'
print('Symbol table .dynsym contains 2 entries:')
print('  1: 0000000000017720    12 FUNC    GLOBAL DEFAULT   12 fcn_00007720')
print('  2: 0000000000000000     0 FUNC    GLOBAL DEFAULT  UND fcn_00007740')
''')
        self.enterContext(patch.dict(os.environ,
                                     {'PATH': str(self.bin) + os.pathsep + os.environ['PATH']}))

    def tool(self, name, code):
        path = self.bin / name
        path.write_text(f'#!{sys.executable}\nimport sys\n' + code, encoding='utf-8')
        path.chmod(0o755)

    def test_build_links_candidate_and_publishes_current(self):
        result = build_candidate(self.analysis, self.diff,
                                 selected=[{'rva': 0x7720, 'symbol': 'fcn_00007720'}])
        self.assertTrue(result['ok'], result['manifest'])
        self.assertEqual(result['failures'], [])
        self.assertEqual((self.diff / 'candidates/current.so').read_bytes(), b'candidate-lib')
        manifest = read_json(self.diff / 'candidates/current.json')
        self.assertEqual(manifest['id'], result['manifest']['id'])
        self.assertEqual(result['manifest']['selected'],
                         [{'rva': 0x7720, 'symbol': 'fcn_00007720', 'present': True}])
        # D1：编译单元 = 选中函数，同模块未选中的 other.c 完全不参与。
        self.assertEqual(list(result['manifest']['units']), ['u-00007720.c'])
        # D4：UND 符号映射回 original RVA（增量替换的依赖逃逸表）。
        self.assertEqual(result['manifest']['redirects'], {'fcn_00007740': 0x7740})
        self.assertEqual(read_json(self.diff / 'candidates/current.json')['redirects'],
                         {'fcn_00007740': 0x7740})

    def test_unrecovered_function_in_same_module_does_not_block(self):
        broken = (begin({'v': 1, 'id': 'f00007730', 'origins': ['0x7730']}) + '\n'
                  'long fcn_00007730(void) {\n  return BROKEN;\n}\n\n'
                  + end('f00007730') + '\n')
        (self.analysis / 'source/src/text.c').write_text(GOOD + broken, encoding='utf-8')
        result = build_candidate(self.analysis, self.diff,
                                 selected=[{'rva': 0x7720, 'symbol': 'fcn_00007720'}])
        self.assertTrue(result['ok'])
        self.assertEqual(result['failures'], [])

    def test_failing_selected_unit_reports_its_own_errors(self):
        broken = (begin({'v': 1, 'id': 'f00007730', 'origins': ['0x7730']}) + '\n'
                  'long fcn_00007730(void) {\n  return BROKEN;\n}\n\n'
                  + end('f00007730') + '\n')
        (self.analysis / 'source/src/text.c').write_text(GOOD + broken, encoding='utf-8')
        with patch('differential.candidate._symbols', return_value=([], [])):
            result = build_candidate(self.analysis, self.diff, selected=[
                {'rva': 0x7720, 'symbol': 'fcn_00007720'},
                {'rva': 0x7730, 'symbol': 'fcn_00007730'}])
        self.assertFalse(result['ok'])
        self.assertEqual([failure['rvas'] for failure in result['failures']], [[0x7730]])
        self.assertIn('BROKEN', result['failures'][0]['error'])
        self.assertIn('BROKEN', result['failures'][0]['excerpt']['0x7730'][0])
        # 可编译的单元照常链接：反例只针对坏单元。
        self.assertTrue((self.diff / 'candidates/current.so').exists())


class DifferentialFlowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.analysis = self.root / 'sample-sha'
        (self.analysis / 'source/src').mkdir(parents=True)
        (self.analysis / 'source/src/text.c').write_text(GOOD + OTHER, encoding='utf-8')
        (self.analysis / 'binary').mkdir()
        original = self.analysis / 'binary/original.so'
        original.write_bytes(b'\x7fELF\x02\x01' + b'\0' * 10 + b'\x03\x00\xb7\x00')
        import hashlib
        with sqlite3.connect(self.analysis / 'index.sqlite') as conn:
            conn.execute('CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT)')
            conn.execute('INSERT INTO metadata VALUES (?,?)',
                         ('sha256', hashlib.sha256(original.read_bytes()).hexdigest()))
        self.reader = SimpleNamespace(directory=self.analysis,
                                      catalog=lambda: {'functions': [
                                          {'rva': 0x7720, 'name': 'fcn_00007720', 'instructions': 12},
                                          {'rva': 0x7740, 'name': 'fcn_00007740', 'instructions': 9}]})
        self.saved = {}
        self.jobs = []

    def rehost_terminal(self):
        harness = self.root / 'business-harness'
        harness.mkdir(exist_ok=True)
        write_json(self.analysis / 'harness.json', {'path': str(harness)})
        task = self.analysis / 'tasks/harness-1'
        task.mkdir(parents=True)
        write_json(task / 'contract.json', {'harness': str(harness)})
        write_json(task / 'state.json', {'id': 'harness-1', 'mode': 'harness', 'status': 'observed',
                                         'created_at': 1})

    @contextmanager
    def feed(self):
        """拦截 knowledge 写入与 Recovery 提交；Recovery 队列视作空闲。"""

        def save(reader, updates):
            self.saved.update(updates)

        def start(reader, rvas=None, **kwargs):
            job = {'id': f'job-{len(self.jobs)}', 'rvas': rvas}
            self.jobs.append(job)
            return job

        with patch('differential.workflow.save_knowledge_batch', side_effect=save), \
                patch('differential.workflow.start_recovery', side_effect=start), \
                patch('differential.workflow.recovery_snapshot', return_value=[]):
            yield

    def built(self, identifier, ok=True, failures=()):
        return {'ok': ok, 'build': self.analysis / 'candidates' / identifier,
                'manifest': {'id': identifier, 'at': 1, 'selected': []}, 'failures': list(failures)}

    def diff_harness(self):
        diff = self.analysis.parent / 'sample-sha-diff'
        diff.mkdir(parents=True, exist_ok=True)
        harness = self.root / 'diff-harness'
        harness.mkdir(exist_ok=True)
        if not (diff / 'checker.py').exists():
            shutil.copyfile(differential.WORKFLOWS / 'checker.py', diff / 'checker.py')
        cases = differential._cases_file(diff, differential._selected(self.reader, 3))
        write_json(diff / 'harness.json', {'path': str(harness), 'cases': str(cases),
                                           'checker': str(diff / 'checker.py'),
                                           'parameters': {'main_class': 'lightre.DifferHarness'},
                                           'candidate': 'candidates/current.so'})
        return diff

    def test_gate_waits_for_rehost_terminal_state(self):
        state = differential.continue_differential(self.reader)
        self.assertEqual(state['status'], 'waiting_rehost')
        self.assertTrue((self.root / 'sample-sha-diff/differential.json').exists())
        reported = differential.status(self.analysis)
        self.assertEqual(reported['status'], 'waiting_rehost')
        self.assertEqual(reported['rehost']['status'], 'absent')

    def test_build_failure_records_counterexample_and_feeds_recovery(self):
        self.rehost_terminal()
        failures = [{'module': 'text.c', 'error': 'boom', 'rvas': [0x7730],
                     'excerpt': {'0x7730': ['text.c:9:3: error: use of undeclared identifier BROKEN']}},
                    {'module': 'other.c', 'error': 'unrelated', 'rvas': [0x9999]}]
        with patch('differential.workflow.build_candidate',
                   return_value=self.built('b1', ok=False, failures=failures)), self.feed():
            state = differential.continue_differential(self.reader)
        self.assertEqual(state['status'], 'build_failed')
        self.assertEqual(state['recovery_task'], 'job-0')
        # 回流有界：other.c 不含选中函数，其失败不进入本轮反馈。
        self.assertEqual(self.jobs[0]['rvas'], [0x7730])
        self.assertIn('### 差分反例（build-b1）', self.saved[0x7730])
        # 错误原文随 knowledge 自包含送达 Recovery prompt。
        self.assertIn('use of undeclared identifier BROKEN', self.saved[0x7730])
        self.assertNotIn(0x9999, self.saved)
        evidence = read_json(state['counterexample'])
        self.assertEqual(evidence['kind'], 'build')
        self.assertEqual(evidence['failures'][0]['rvas'], [0x7730])

    def test_repeated_identical_failures_stall_instead_of_looping(self):
        self.rehost_terminal()
        failures = [{'module': 'text.c', 'error': 'boom', 'rvas': [0x7730],
                     'excerpt': {'0x7730': ['text.c:9:3: error: boom']}}]
        built = self.built('b1', ok=False, failures=failures)
        with patch('differential.workflow.build_candidate', return_value=built), self.feed():
            first = differential.continue_differential(self.reader)
            second = differential.continue_differential(self.reader)
        self.assertEqual(first['status'], 'build_failed')
        self.assertEqual(second['status'], 'stalled')
        self.assertEqual(len(self.jobs), 1)

    def verification(self, rows):
        return {'passed': all(row.get('match') for row in rows), 'run': 'runs/r1',
                'runs': [{'case': 'fn-0x7720',
                          'observation': {'missing_environment': [], 'differential': rows}}]}

    def test_mismatch_round_trips_selected_functions_to_recovery(self):
        self.rehost_terminal()
        self.diff_harness()
        with patch('differential.workflow.build_candidate', return_value=self.built('b2')), \
                patch('differential.workflow.verify_harness',
                      return_value=self.verification([{'rva': '0x7720', 'match': False}])), \
                self.feed():
            state = differential.continue_differential(self.reader)
        self.assertEqual(state['status'], 'mismatch')
        self.assertEqual(self.jobs[0]['rvas'], [0x7720])
        evidence = read_json(state['counterexample'])
        self.assertEqual(evidence['kind'], 'mismatch')

    def test_matching_function_set_concludes_matched(self):
        self.rehost_terminal()
        self.diff_harness()
        with patch('differential.workflow.build_candidate', return_value=self.built('b3')), \
                patch('differential.workflow.verify_harness',
                      return_value=self.verification([{'rva': '0x7720', 'match': True}])), \
                self.feed():
            state = differential.continue_differential(self.reader)
        self.assertEqual(state['status'], 'matched')
        self.assertEqual(state['candidate']['failures'], 0)

    def rejected(self, row, differences):
        """checker 拒绝的运行：harness 可能自报 match=true，以 checker 为准。"""
        return {'passed': False, 'run': 'runs/r1',
                'runs': [{'case': 'fn-0x7720', 'status': 'mismatch', 'passed': False,
                          'differences': differences,
                          'observation': {'missing_environment': [],
                                          'differential': [{'rva': '0x7720', 'match': True, **row}]}}]}

    def test_checker_rejection_overrides_harness_match_claim(self):
        self.rehost_terminal()
        self.diff_harness()
        report = self.rejected({'original': {'return': 1, 'instructions': 5},
                                'candidate': {'return': 2, 'instructions': 4}},
                               ['0x7720: return differs'])
        with patch('differential.workflow.build_candidate', return_value=self.built('b5')), \
                patch('differential.workflow.verify_harness', return_value=report), self.feed():
            state = differential.continue_differential(self.reader)
        # 修复前：自报 match=true 让真实差异落进 error，既不回流也不修 harness。
        self.assertEqual(state['status'], 'mismatch')
        self.assertEqual(self.jobs[0]['rvas'], [0x7720])
        row = read_json(state['counterexample'])['rows'][0]
        self.assertIn('0x7720: return differs', row['checker_differences'])

    def test_checker_rejection_without_semantic_difference_goes_to_harness_repair(self):
        self.rehost_terminal()
        self.diff_harness()
        report = self.rejected({'original': {'return': 1, 'instructions': 5},
                                'candidate': {'return': 1, 'instructions': 4}},
                               ['Observed candidate_sha256 differs from the Run candidate'])
        with patch('differential.workflow.build_candidate', return_value=self.built('b6')), \
                patch('differential.workflow.verify_harness', return_value=report), \
                patch('differential.workflow._latest_task', return_value=self.root / 'task'), \
                patch('rehost.workflow.resume', return_value={'status': 'limit'}) as resume, \
                self.feed():
            state = differential.continue_differential(self.reader)
        resume.assert_called_once()
        self.assertEqual(self.jobs, [])
        self.assertEqual(state['status'], 'error')
        self.assertIn('candidate_sha256', state['problems'][0]['differences'][0])

    def test_unexecuted_side_is_a_harness_problem_not_a_counterexample(self):
        self.rehost_terminal()
        self.diff_harness()
        report = self.rejected({'original': {'return': 1, 'instructions': 5},
                                'candidate': {'return': 1, 'instructions': 0}},
                               ['0x7720 candidate: side reports no real execution (instructions missing)'])
        with patch('differential.workflow.build_candidate', return_value=self.built('b7')), \
                patch('differential.workflow.verify_harness', return_value=report), \
                patch('differential.workflow._latest_task', return_value=self.root / 'task'), \
                patch('rehost.workflow.resume', return_value={'status': 'limit'}) as resume, \
                self.feed():
            state = differential.continue_differential(self.reader)
        resume.assert_called_once()
        self.assertEqual(self.jobs, [])
        self.assertEqual(state['problems'][0]['status'], 'not_executed')

    def test_repeated_identical_mismatch_stalls_even_across_recovery_wait(self):
        self.rehost_terminal()
        self.diff_harness()
        rows = [{'rva': '0x7720', 'match': False,
                 'original': {'crash': 'pc_rva=0x7768', 'instructions': 8},
                 'candidate': {'crash': 'pc_rva=0x1062c', 'instructions': 21}}]
        with patch('differential.workflow.build_candidate', return_value=self.built('b8')), \
                patch('differential.workflow.verify_harness', return_value=self.verification(rows)), \
                self.feed():
            first = differential.continue_differential(self.reader)
            with patch('differential.workflow.recovery_snapshot', return_value=[{'status': 'queued'}]):
                waiting = differential.continue_differential(self.reader)
            second = differential.continue_differential(self.reader)
        self.assertEqual(first['status'], 'mismatch')
        self.assertEqual(waiting['status'], 'waiting_recovery')
        self.assertEqual(waiting['mismatch_signature'], first['mismatch_signature'])
        self.assertEqual(second['status'], 'stalled')
        self.assertEqual(len(self.jobs), 1)

    def test_build_failure_signature_survives_recovery_wait(self):
        self.rehost_terminal()
        failures = [{'module': 'text.c', 'error': 'boom', 'rvas': [0x7730],
                     'excerpt': {'0x7730': ['text.c:9:3: error: boom']}}]
        with patch('differential.workflow.build_candidate',
                   return_value=self.built('b9', ok=False, failures=failures)), self.feed():
            first = differential.continue_differential(self.reader)
            with patch('differential.workflow.recovery_snapshot', return_value=[{'status': 'running'}]):
                differential.continue_differential(self.reader)
            second = differential.continue_differential(self.reader)
        self.assertEqual(first['status'], 'build_failed')
        self.assertEqual(second['status'], 'stalled')
        self.assertEqual(len(self.jobs), 1)

    def test_wave_growth_reassociates_same_harness_with_bigger_cases(self):
        self.rehost_terminal()
        self.diff_harness()
        # 已有关联的用例集只有 1 个函数（首轮），扩到 2 个触发 wave 重关联。
        diff = self.analysis.parent / 'sample-sha-diff'
        write_json(diff / 'cases.json',
                   differential._case_rows(differential._selected(self.reader, 1)))
        with patch('differential.workflow.build_candidate', return_value=self.built('b4')), \
                patch('rehost.workflow.run_task',
                      return_value={'status': 'limit'}) as run, self.feed():
            state = differential.continue_differential(self.reader, functions=2)
        run.assert_called_once()
        self.assertTrue((self.root / 'sample-sha-diff/cases-0002.json').is_file())
        self.assertEqual(len(read_json(self.root / 'sample-sha-diff/cases-0002.json')), 2)
        config = read_json(self.root / 'sample-sha-diff/harness.json')
        self.assertTrue(config['cases'].endswith('cases-0002.json'))
        self.assertIn('candidate', config)
        self.assertTrue((self.root / 'sample-sha-diff/harness.wave-0002.json').is_file())
        self.assertNotEqual(state['status'], 'matched')


if __name__ == '__main__':
    unittest.main()
