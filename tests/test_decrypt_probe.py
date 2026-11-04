"""Decryption-layer probe: agent concludes, tool validates schema and evidence only."""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from analyzers.decrypt_task import probe
from lightre.workspace import RESULT_SCHEMA, WorkspaceReader


class DecryptProbeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.directory = self.root / 'sample'
        (self.directory / 'binary').mkdir(parents=True)
        (self.directory / 'binary/original.so').write_bytes(b'\x7fELF')
        with sqlite3.connect(self.directory / 'index.sqlite') as conn:
            conn.executescript("""
                CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE functions (rva INTEGER PRIMARY KEY, name TEXT,
                                        instructions INTEGER, ranges TEXT);
                INSERT INTO functions VALUES (4,'initNative',9,'[]');
            """)
            conn.executemany('INSERT INTO metadata VALUES (?,?)', {
                'name': 'sample', 'sha256': 'a' * 64, 'source_path': '/inputs/test.so',
                'state': 'ready', 'schema_version': RESULT_SCHEMA,
            }.items())
        self.reader = WorkspaceReader(self.directory)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.enterContext(patch.dict(os.environ, {
            'PATH': str(self.bin) + os.pathsep + os.environ['PATH'],
            'LIGHTRE_CODEX_BIN': str(self.bin / 'codex')}))

    def codex(self, conclusion):
        code = f'''
import json, sys
from pathlib import Path
prompt = sys.stdin.read()
line = [item for item in prompt.splitlines() if item.startswith("结论输出：")][0]
Path(line.split("：", 1)[1].strip()).write_text(json.dumps({conclusion!r}))
Path(sys.argv[sys.argv.index('-o') + 1]).write_text('完成。\\n正文。\\n')
print('{{"type":"turn.completed"}}')
'''
        path = self.bin / 'codex'
        path.write_text(f'#!{sys.executable}\n' + code, encoding='utf-8')
        path.chmod(0o755)

    def test_conclusion_with_evidence_is_persisted(self):
        self.codex({'encrypted': False,
                    'evidence': ['动态对比：取指首读与输入逐字节一致（记录：probe.log）'],
                    'transform_candidates': [], 'notes': '无装载期变换'})
        result = probe(self.directory, timeout=60)
        self.assertNotIn('error', result)
        saved = json.loads((self.directory / 'decrypt/probe.json').read_text())
        self.assertIs(saved['encrypted'], False)
        self.assertTrue(saved['evidence'])
        self.assertIn('task', saved)

    def test_conclusion_without_evidence_is_rejected(self):
        self.codex({'encrypted': True, 'evidence': [], 'transform_candidates': [],
                    'notes': '猜测'})
        result = probe(self.directory, timeout=60)
        self.assertIn('error', result)
        self.assertFalse((self.directory / 'decrypt/probe.json').exists())


if __name__ == '__main__':
    unittest.main()
