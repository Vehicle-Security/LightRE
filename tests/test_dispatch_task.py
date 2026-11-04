"""Agent-side dispatch resolution: fake codex emits candidate tables, tool validates."""

import os
import sqlite3
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from analyzers.dispatch_task import resolve
from utils.records import read_json


def elf_with_tables(blobs):
    """最小 ELF64：PT_LOAD 使 vaddr == 文件偏移；blobs = {vaddr: int32 列表}。"""
    size = max(address + 4 * len(values) for address, values in blobs.items())
    data = bytearray(size)
    data[:4] = b'\x7fELF'
    data[4:7] = bytes([2, 1, 1])
    struct.pack_into('<Q', data, 0x20, 0x40)
    struct.pack_into('<HH', data, 0x36, 0x38, 1)
    struct.pack_into('<IIQQQQ', data, 0x40, 1, 5, 0, 0, 0, size)
    for address, values in blobs.items():
        data[address:address + 4 * len(values)] = struct.pack(f'<{"i" * len(values)}', *values)
    return bytes(data)


class DispatchTaskTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / 'binary').mkdir(parents=True)
        rows = [
            (0x1000, 'cmp w8,#0x2'),
            (0x1004, 'b.hi 0x1fff'),
            (0x1008, 'adrp x11,0x2000'),
            (0x100c, 'add x11,x11,#0x0'),
            (0x1010, 'adr x9,0x1010'),
            (0x1014, 'ldrsw x10,[x11, x8, LSL #0x2]'),
            (0x1018, 'add x9,x9,x10'),
            (0x101c, 'br x9'),
            (0x1020, 'mov w0,w0'),
            (0x1100, 'mov w1,w1'),
            (0x1200, 'mov w2,w2'),
            (0x1204, 'br x20'),       # 快速通道解不了：留给 agent
        ]
        rows += [(rva, 'mov wzr,wzr') for rva in range(0x1024, 0x1100, 4)]
        rows += [(rva, 'mov wzr,wzr') for rva in range(0x1104, 0x1200, 4)]
        rows.sort()
        self.function = {'rva': 0x1000, 'instructions': len(rows)}
        self.root.joinpath('binary/original.so').write_bytes(elf_with_tables({
            0x2000: [0x10, 0xF0, 0x1F0],           # 快速通道的表
            0x2100: [0x40, 0x50],                  # agent 候选的表（锚点 0x1000）
        }))
        with sqlite3.connect(self.root / 'index.sqlite') as conn:
            conn.execute('CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT)')
            conn.execute("INSERT INTO metadata VALUES ('base','0')")
            conn.execute('CREATE TABLE assembly (rva INTEGER, bytes TEXT, opcode TEXT)')
            conn.executemany('INSERT INTO assembly VALUES (?,?,?)',
                             [(rva, '00000000', opcode) for rva, opcode in rows])
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.enterContext(patch.dict(os.environ, {
            'PATH': str(self.bin) + os.pathsep + os.environ['PATH'],
            'LIGHTRE_CODEX_BIN': str(self.bin / 'codex')}))

    def codex(self, candidates):
        import json
        self.tool('codex', f'''
import json, sys
from pathlib import Path
prompt = sys.stdin.read()
line = [item for item in prompt.splitlines() if item.startswith("候选输出：")][0]
Path(line.split("：", 1)[1].strip()).write_text(json.dumps({candidates!r}))
Path(sys.argv[sys.argv.index('-o') + 1]).write_text('完成。\\n正文。\\n')
print('{{"type":"turn.completed"}}')
''')

    def tool(self, name, code):
        path = self.bin / name
        path.write_text(f'#!{sys.executable}\nimport sys\n' + code, encoding='utf-8')
        path.chmod(0o755)

    def test_agent_candidate_is_validated_and_merged(self):
        self.codex([{'site_rva': 0x1204, 'table_rva': 0x2100, 'encoding': 'rel32',
                     'anchor_rva': 0x1000, 'count': 2, 'note': 'fixture'}])
        result = resolve(self.root, self.function, rounds=2, timeout=60)
        artifact = result['artifact']
        self.assertEqual(result['summary']['validated'], 1)
        self.assertEqual(result['summary']['unresolved'], [])
        self.assertEqual([table['source'] for table in artifact['tables']],
                         ['rodata', 'agent'])
        self.assertEqual(artifact['tables'][1]['cases'][0]['target'], 0x1040)
        saved = read_json(self.root / 'dispatch/tables.json')
        self.assertTrue(all(site['resolved'] for site in saved['sites']))

    def test_invalid_candidate_is_rejected_without_burning_rounds(self):
        # 落点越界：整表拒绝；无新解析立即停轮。
        self.codex([{'site_rva': 0x1204, 'table_rva': 0x2100, 'encoding': 'rel32',
                     'anchor_rva': 0x1000, 'count': 2, 'note': 'bad'}])
        self.root.joinpath('binary/original.so').write_bytes(elf_with_tables({
            0x2000: [0x10, 0xF0, 0x1F0],
            0x2100: [0x40, 0x9000],                 # 第二项越界
        }))
        result = resolve(self.root, self.function, rounds=3, timeout=60)
        self.assertEqual(result['summary']['validated'], 0)
        self.assertEqual(result['summary']['rejected'], 1)
        self.assertEqual(result['summary']['unresolved'], [0x1204])
        self.assertEqual(len(result['summary']['rounds']), 1)


if __name__ == '__main__':
    unittest.main()
