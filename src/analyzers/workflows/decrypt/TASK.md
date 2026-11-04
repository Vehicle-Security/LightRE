原始 SO：{{BINARY}}
函数目录（JSON，含装载链候选）：{{CATALOG}}
既有业务 harness 目录（已通过契约观察，可参考其加载与调用方式）：{{HARNESS}}
任务目录（调查代码、探针与产出写这里）：{{TASK_DIR}}
只读配套资料：
{{MATERIALS}}

结论输出：{{TASK_DIR}}/probe.json
格式：

```json
{"encrypted": false,
 "evidence": ["动态对比：取指首读 0x1234 处 16 字节与输入偏移 0 处逐字节一致（记录：…）"],
 "transform_candidates": [{"rva": "0x9a40", "reason": "对输入缓冲区逐字节异或，密钥来自…"}],
 "notes": "无装载期变换；流式依赖未观察到/观察到（注明证据）"}
```

- `encrypted`：装载期是否存在字节码变换（布尔；未确定按 false 写并在 notes 说明）。
- `evidence`：非空证据列表，每条注明来源；没有证据的结论会被外层拒绝。
- `transform_candidates`：候选变换函数（RVA+理由），无则空列表。
