目标函数 RVA（需采集 trace）：
{{RVAS}}
原始 SO：{{BINARY}}
差分 harness 目录（参考其加载方式，不改该工程）：{{HARNESS}}
任务目录（trace hook 复本与产出写这里）：{{TASK_DIR}}
可复用跳转采集器源码：{{TRACE_RECORDER}}

结论输出：{{TASK_DIR}}/traces.json
格式：JSON 对象，key 是 RVA（十进制），value 是单次执行 trace：

```json
{<rva>: {
  "rva": "<rva_hex>",
  "entry_registers": {"x0": "0x1234", "x1": "0x8", "sp": "0x7fff1234"},
  "exit_registers": {"x0": "0x1244", "sp": "0x7fff1234"},
  "memory_accesses": [{"kind": "write", "addr": "0x1234", "size": 8, "value": "0x5678"}],
  "call_targets": [{"rva": "0x76e0", "args": ["0x1234"], "return": "0x0"}],
  "jumps": [{"sequence": 0, "pc": "0x7100000000", "pc_rva": "0x1c20",
             "size": 4, "mnemonic": "br", "op_str": "x17",
             "target_kind": "indirect", "target": "0x7100001234",
             "target_rva": "0x1234", "taken": true,
             "registers": {"x0": "0x0", "x17": "0x7100001234", "sp": "0x7fff1234"},
             "bytes": "11021fd6"}],
  "jump_trace_complete": true,
  "dropped_jumps": 0,
  "instructions_executed": 41,
  "crash": null}}
```

- entry_registers 至少含 x0-x7 和 sp；exit_registers 至少含 x0。
- crash 为 null（正常返回）或 {"pc_rva": "0x7768"}（崩溃位置）。
- jumps 按执行顺序记录全部观察到的控制转移；`target`/`target_rva` 无法从当前
  指令和寄存器确定时必须为 null，不能猜测。`taken` 未能由下一条实际 PC 判断时为
  null。`jump_trace_complete=true` 仅在没有达到事件上限且采集范围覆盖完整目标代码
  时允许使用；否则为 false 并填写 dropped_jumps。
- 每个 RVA 恰好一条 trace（取第一次调用）。
