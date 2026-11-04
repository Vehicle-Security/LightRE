"""Dispatch table extraction on synthetic assembly with a minimal ELF."""

import sqlite3
import struct
import tempfile
import unittest
from pathlib import Path

from analyzers.dispatch import extract, save
from utils.records import read_json


def elf_with_table(table_vaddr, entries):
    """最小 ELF64：单个 PT_LOAD，vaddr == 文件偏移，表字节嵌在指定地址。"""
    size = table_vaddr + 4 * len(entries)
    data = bytearray(size)
    data[:4] = b'\x7fELF'
    data[4:7] = bytes([2, 1, 1])  # 64 位小端 SYSV
    struct.pack_into('<Q', data, 0x20, 0x40)            # e_phoff
    struct.pack_into('<HH', data, 0x36, 0x38, 1)        # e_phentsize, e_phnum
    struct.pack_into('<IIQQQQ', data, 0x40, 1, 5, 0, 0, 0, size)  # PT_LOAD
    data[table_vaddr:table_vaddr + 4 * len(entries)] = struct.pack(
        f'<{"i" * len(entries)}', *entries)
    return bytes(data)


class DispatchTests(unittest.TestCase):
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
            (0x1020, 'mov w0,w0'),   # case 0
            (0x1100, 'mov w1,w1'),   # case 1
            (0x1200, 'mov w2,w2'),   # case 2
            (0x1204, 'br x20'),      # 无模式的间接跳转：如实标记未解析
        ]
        rows += [(rva, 'mov wzr,wzr') for rva in range(0x1024, 0x1100, 4)]
        rows += [(rva, 'mov wzr,wzr') for rva in range(0x1104, 0x1200, 4)]
        rows.sort()
        self.function = {'rva': 0x1000, 'instructions': len(rows)}
        # 表项是相对锚点 0x1010 的有符号偏移。
        self.root.joinpath('binary/original.so').write_bytes(
            elf_with_table(0x2000, [0x10, 0xF0, 0x1F0]))
        with sqlite3.connect(self.root / 'index.sqlite') as conn:
            conn.execute('CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT)')
            conn.execute("INSERT INTO metadata VALUES ('base','0')")
            conn.execute('CREATE TABLE assembly (rva INTEGER, bytes TEXT, opcode TEXT)')
            conn.executemany('INSERT INTO assembly VALUES (?,?,?)',
                             [(rva, '00000000', opcode) for rva, opcode in rows])

    def test_resolves_table_and_marks_unresolved_sites(self):
        artifact = extract(self.root, self.function)
        self.assertEqual(len(artifact['tables']), 1)
        table = artifact['tables'][0]
        self.assertEqual((table['table_rva'], table['anchor_rva'], table['count']),
                         (0x2000, 0x1010, 3))
        self.assertEqual([case['target'] for case in table['cases']],
                         [0x1020, 0x1100, 0x1200])
        self.assertEqual(table['source'], 'rodata')
        self.assertEqual([(site['rva'], site['resolved']) for site in artifact['sites']],
                         [(0x101c, True), (0x1204, False)])
        self.assertEqual([handler['entry_rva'] for handler in artifact['handlers']],
                         [0x1020, 0x1100, 0x1200])

    def test_save_writes_the_workspace_artifact(self):
        artifact = save(self.root, self.function)
        saved = read_json(self.root / 'dispatch/tables.json')
        self.assertEqual(saved['function'], 0x1000)
        self.assertEqual(saved['sites'], artifact['sites'])

    def test_out_of_range_targets_reject_the_table(self):
        # 表项指向函数范围外：模式识别存疑，整表不采信。
        self.root.joinpath('binary/original.so').write_bytes(
            elf_with_table(0x2000, [0x10, 0xF0, 0x9000]))
        artifact = extract(self.root, self.function)
        self.assertEqual(artifact['tables'], [])
        self.assertFalse(artifact['sites'][0]['resolved'])


if __name__ == '__main__':
    unittest.main()
