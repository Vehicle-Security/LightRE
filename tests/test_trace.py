"""Trace collection and recovery integration: format, save, load, prompt injection."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from differential.trace import (available_traces, format_trace_for_prompt,
                                 load_trace, save_trace, trace_path)


SAMPLE = {
    'rva': '0x7720',
    'entry_registers': {'x0': '0x1234', 'x1': '0x8', 'sp': '0x7fff1234'},
    'exit_registers': {'x0': '0x1244', 'sp': '0x7fff1234'},
    'memory_accesses': [{'kind': 'write', 'addr': '0x1234', 'size': 8, 'value': '0x5678'},
                        {'kind': 'read', 'addr': '0x5678', 'size': 4, 'value': '0x9abc'}],
    'call_targets': [{'rva': '0x76e0', 'args': ['0x1234'], 'return': '0x0'}],
    'jumps': [{'sequence': 0, 'pc': '0x7100001c20', 'pc_rva': '0x1c20',
               'size': 4, 'mnemonic': 'br', 'op_str': 'x17',
               'target_kind': 'indirect', 'target': '0x7100001234',
               'target_rva': '0x1234', 'taken': True,
               'registers': {'x17': '0x7100001234'}, 'bytes': '11021fd6'}],
    'jump_trace_complete': True,
    'dropped_jumps': 0,
    'instructions_executed': 41,
    'crash': None,
}


class TraceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_save_and_load_roundtrip(self):
        save_trace(self.root, 0x7720, SAMPLE)
        self.assertTrue(trace_path(self.root, 0x7720).exists())
        loaded = load_trace(self.root, 0x7720)
        self.assertEqual(loaded['rva'], '0x7720')
        self.assertEqual(loaded['entry_registers']['x0'], '0x1234')
        self.assertIn(0x7720, available_traces(self.root))

    def test_missing_fields_rejected(self):
        bad = dict(SAMPLE)
        del bad['entry_registers']
        with self.assertRaises(ValueError):
            save_trace(self.root, 0x7720, bad)

    def test_load_missing_returns_none(self):
        self.assertIsNone(load_trace(self.root, 0x9999))

    def test_format_includes_all_sections(self):
        text = format_trace_for_prompt(SAMPLE)
        self.assertIn('入口寄存器', text)
        self.assertIn('出口寄存器', text)
        self.assertIn('调用目标', text)
        self.assertIn('内存访问', text)
        self.assertIn('控制转移', text)
        self.assertIn('0x1234', text)
        self.assertIn('执行指令数', text)

    def test_format_crash(self):
        crashed = {**SAMPLE, 'crash': {'pc_rva': '0x7768'}, 'exit_registers': {}}
        text = format_trace_for_prompt(crashed)
        self.assertIn('崩溃', text)
        self.assertNotIn('出口寄存器', text)

    def test_register_truncation_keeps_argument_registers_in_numeric_order(self):
        registers = {f'x{index}': hex(index) for index in range(31)}
        registers.update(sp='0x7fff0000', pc='0x1000')
        text = format_trace_for_prompt({**SAMPLE, 'entry_registers': registers})
        line = next(line for line in text.splitlines() if line.startswith('入口寄存器'))
        shown = [item.split('=')[0] for item in line.split('：', 1)[1].split(', ')[:-1]]
        # 字典序会是 x0, x1, x10…x19；参数寄存器 x2–x7 必须保留且按编号排列。
        self.assertEqual(shown, [f'x{index}' for index in range(12)])
        self.assertTrue(line.endswith('… 共 33 个'))

    def test_malformed_jump_rejected(self):
        bad = {**SAMPLE, 'jumps': [{'pc': '0x1'}]}
        with self.assertRaises(ValueError):
            save_trace(self.root, 0x7720, bad)


class TraceTaskTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.directory = self.root / 'sample'
        (self.directory / 'binary').mkdir(parents=True)
        (self.directory / 'binary/original.so').write_bytes(b'\x7fELF')
        self.directory.mkdir(exist_ok=True)

    def test_agent_output_validated_and_saved(self):
        import json, os, sys
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        codex = bin_dir / 'codex'
        traces = {str(0x7720): SAMPLE}
        codex.write_text(
            f'#!{sys.executable}\nimport json, sys\n'
            f'from pathlib import Path\n'
            f'prompt = sys.stdin.read()\n'
            f'line = [l for l in prompt.splitlines() if l.startswith("结论输出：")][0]\n'
            f'Path(line.split("：", 1)[1].strip()).write_text(json.dumps({traces!r}))\n'
            f'Path(sys.argv[sys.argv.index("-o") + 1]).write_text("done\\n")\n'
            f'print("{{\\"type\\":\\"turn.completed\\"}}")\n', encoding='utf-8')
        codex.chmod(0o755)
        self.enterContext(patch.dict(os.environ, {
            'PATH': str(bin_dir) + os.pathsep + os.environ['PATH'],
            'LIGHTRE_CODEX_BIN': str(codex)}))
        from differential.trace_task import collect
        result = collect(self.directory, [0x7720], timeout=60)
        self.assertEqual(result['collected'], 1)
        self.assertEqual(result['rejected'], 0)
        self.assertTrue((self.directory / 'traces' / '0x00007720.json').exists())

    def test_invalid_trace_rejected(self):
        import json, os, sys
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        codex = bin_dir / 'codex'
        bad = {str(0x7720): {'rva': '0x7720'}}  # missing fields
        codex.write_text(
            f'#!{sys.executable}\nimport json, sys\n'
            f'from pathlib import Path\n'
            f'prompt = sys.stdin.read()\n'
            f'line = [l for l in prompt.splitlines() if l.startswith("结论输出：")][0]\n'
            f'Path(line.split("：", 1)[1].strip()).write_text(json.dumps({bad!r}))\n'
            f'Path(sys.argv[sys.argv.index("-o") + 1]).write_text("done\\n")\n'
            f'print("{{\\"type\\":\\"turn.completed\\"}}")\n', encoding='utf-8')
        codex.chmod(0o755)
        self.enterContext(patch.dict(os.environ, {
            'PATH': str(bin_dir) + os.pathsep + os.environ['PATH'],
            'LIGHTRE_CODEX_BIN': str(codex)}))
        from differential.trace_task import collect
        result = collect(self.directory, [0x7720], timeout=60)
        self.assertEqual(result['collected'], 0)
        self.assertEqual(result['rejected'], 1)


if __name__ == '__main__':
    unittest.main()
