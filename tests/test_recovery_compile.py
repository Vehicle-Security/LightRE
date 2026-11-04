"""Inner-loop compile acceptance: published functions are compile-checked immediately."""

import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from recovery.jobs import run_task
from recovery.queue import snapshot, submit
from lightre.workspace import RESULT_SCHEMA, WorkspaceReader

CODE = {'rva': '0x4', 'notes': '按汇编恢复，语义未验证'}


class FakeProcess:
    """一个替身同时扮演 codex CLI 与 clang：按命令分派，互不串扰。

    patch subprocess.Popen 会替换全局模块属性，检查_units 里的 clang 也会
    走到这里——所以必须在替身内部区分，而不是只准备 codex 行为。
    """

    def __init__(self, command, **kwargs):
        self.command = [str(item) for item in command]
        self.kwargs = kwargs
        self.pid = os.getpid()
        if self.command[0].endswith('clang'):
            self._clang()
        else:
            self._codex()
        self.stdin = kwargs.get('stdin') or io.BytesIO()

    def _codex(self):
        self.output = Path(self.command[self.command.index('-o') + 1])
        self.returncode = 0

    def _clang(self):
        import sys
        root = Path(self.kwargs.get('cwd') or '.')
        arguments = self.command[1:]
        if '-shared' in arguments:
            (root / 'candidate.so').write_bytes(b'lib')
            self.returncode = 0
            return
        out = Path(arguments[arguments.index('-o') + 1])
        name = arguments[-1]
        text = (root / name).read_text()
        if 'BROKEN' in text:
            line = [index + 1 for index, line in enumerate(text.splitlines())
                    if 'BROKEN' in line][0]
            self.kwargs['stderr'].write(
                f'{name}:{line}:3: error: use of undeclared identifier BROKEN\n'.encode())
            self.returncode = 1
            return
        out.write_bytes(b'object')
        self.returncode = 0

    def poll(self):
        if self.command[0].endswith('clang'):
            return self.returncode
        self.output.write_text(json.dumps({'results': [
            {**CODE, 'code': CODE['code']}]}, ensure_ascii=False))
        return 0

    def wait(self, timeout=None):
        # storage.execute 以 wait() 的返回值记录 exit_code：必须如实回传。
        return self.returncode


class CompileFollowupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.reader = self.make_reader()
        for target in ('recovery.jobs.prepare_references',):
            reference = patch(target, return_value={'status': 'unavailable'})
            reference.start()
            self.addCleanup(reference.stop)
        for target in ('recovery.jobs.format_code', 'recovery.source.format_code'):
            formatter = patch(target, side_effect=lambda reader, code: code)
            formatter.start()
            self.addCleanup(formatter.stop)
        # 假 clang 可执行文件：check_units 通过 PATH 找到它（替身按命令分派）。
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        clang = self.bin / 'clang'
        clang.write_text(f'#!{sys.executable}\nimport sys\nsys.exit(0)\n', encoding='utf-8')
        clang.chmod(0o755)
        self.enterContext(patch.dict(os.environ,
                                     {'PATH': str(self.bin) + os.pathsep + os.environ['PATH']}))

    def make_reader(self):
        directory = self.root / 'sample'
        directory.mkdir()
        with sqlite3.connect(directory / 'index.sqlite') as conn:
            conn.executescript("""
                CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE functions (rva INTEGER PRIMARY KEY, name TEXT,
                                        instructions INTEGER, ranges TEXT);
                CREATE TABLE assembly (function_rva INTEGER, ordinal INTEGER,
                                       rva INTEGER, bytes TEXT, opcode TEXT);
                INSERT INTO functions VALUES (4,'test',3,'[]');
            """)
            conn.executemany('INSERT INTO metadata VALUES (?,?)', {
                'name': 'sample', 'sha256': 'a' * 64, 'source_path': '/inputs/test.so',
                'state': 'ready', 'schema_version': RESULT_SCHEMA,
            }.items())
        return WorkspaceReader(directory)

    def run_targeted(self, code):
        CODE['code'] = code
        with patch('recovery.queue._ensure_worker'), \
                patch('recovery.queue.shutil.which', return_value='/fake/codex'):
            task = submit(self.reader, rvas=[4])
            with patch('recovery.jobs.subprocess.Popen', FakeProcess), \
                    patch('recovery.jobs.signal.signal'):
                run_task(self.reader, task['id'])
        return task, json.loads((Path(task['directory']) / 'state.json').read_text())

    def test_published_function_with_compile_error_gets_immediate_followup(self):
        task, state = self.run_targeted('int test(void) {\n  return BROKEN;\n}')
        self.assertEqual(state['status'], 'partial')
        self.assertIn(4, [int(key, 16) for key in state.get('compile_failures', {})])
        followup = next(job for job in snapshot(self.reader)
                        if job['id'] == state.get('compile_followup_id'))
        self.assertEqual(followup['parent_task'], task['id'])
        self.assertEqual(followup['mode'], 'targeted')
        self.assertEqual(followup['rvas'], [4])
        from recovery import read_knowledge
        notes = read_knowledge(self.reader, 4)
        self.assertIn('### 编译反例', notes)
        self.assertIn('use of undeclared identifier BROKEN', notes)

    def test_compiling_output_needs_no_followup(self):
        _, state = self.run_targeted('int test(void) {\n  return 4;\n}')
        self.assertEqual(state['status'], 'complete')
        self.assertNotIn('compile_followup_id', state)


if __name__ == '__main__':
    unittest.main()
