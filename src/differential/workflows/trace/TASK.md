目标函数 RVA（需采集 trace）：
{{RVAS}}
原始 SO：{{BINARY}}
差分 harness 目录（参考其加载方式，不改该工程）：{{HARNESS}}
任务目录（trace hook 复本与产出写这里）：{{TASK_DIR}}

结论输出：{{TASK_DIR}}/traces.json
格式：JSON 对象，key 是 RVA（十进制），value 是单次执行 trace：

```json
{<rva>: {
  "rva": "<rva_hex>",
  "entry_registers": {"x0": "0x1234", "x1": "0x8", "sp": "0x7fff1234"},
  "exit_registers": {"x0": "0x1244", "sp": "0x7fff1234"},
  "memory_accesses": [{"kind": "write", "addr": "0x1234", "size": 8, "value": "0x5678"}],
  "call_targets": [{"rva": "0x76e0", "args": ["0x1234"], "return": "0x0"}],
  "instructions_executed": 41,
  "crash": null}}
```

- entry_registers 至少含 x0-x7 和 sp；exit_registers 至少含 x0。
- crash 为 null（正常返回）或 {"pc_rva": "0x7768"}（崩溃位置）。
- 每个 RVA 恰好一条 trace（取第一次调用）。
