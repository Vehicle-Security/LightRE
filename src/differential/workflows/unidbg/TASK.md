{{ DESCRIPTION if DESCRIPTION is not none else '实现差分 harness：原始 SO 与 candidate 同场加载、同输入调用、逐用例比对，直到固定契约通过。' }}

原始 SO：{{BINARY}}
SHA256：{{SHA256}}
candidate：{{CANDIDATE}}（当前构建；每次运行由外层复制进 Run，路径见第 4 个命令行参数）
固定差分用例：{{CASES}}
恢复源码（只读参考，理解函数语义用）：{{SOURCES}}

每次从零实现目标 Java harness，不复制已有目标的 Java 工程或固定环境。
先核对 candidate 实际导出符号与用例 RVA，再实现调用与比对。
candidate 是被验证对象：不得为让它通过而修改、包装或部分重实现其逻辑；
环境补齐只作用于让两侧都能自然执行。

公共调用协议：`lightre.DifferHarness SO request.json observation.json candidate.so`。
相对输入路径按 request.json 所在目录解析；调查脚本放入 src/ 进入 Run 快照。

增量替换（模式 C，按任务要求启用）：Run 目录另含 `candidate-redirects.json`
（candidate 的 UND 符号 → original RVA 映射，工具快照并校验哈希）。用它把
candidate 对未恢复依赖的引用解析到 original 实现加载后的地址；替换被验证
函数时 hook 其入口 RVA，把 PC 设为 candidate 符号地址——参数已在 x0-x7、
LR 归原调用链，candidate `ret` 即回原链。两侧数据对象也按此表指向 original
实例，candidate 不得自带全局副本。

观察格式（有独立 checker，含全部验收判据）：

```json
{"status":"returned","entry":"差分入口与 ABI 调查说明","candidate_sha256":"…",
 "differential":[{"rva":"0x76e0","args":[…],
   "original":{"return":0,"instructions":41},"candidate":{"return":0,"instructions":39},
   "match":true}],
 "missing_environment":[],"assumed_environment":[]}
```

- original 按 模块基址+RVA 调用（如 Module.callFunction(offset, …) 或等价机制），
  candidate 按符号名调用；两侧使用同一 request 物化的等价参数。
- args 规格：`{"kind":"int","value":N}` 直接进寄存器（x0..x7）；
  `{"kind":"scratch","size":N}` 在目标进程各自分配同尺寸零填充缓冲区，
  两侧指针指向各自的分配，互不串扰。
- 每侧如实记录真实执行计数（instructions>0）或崩溃位置（`crash` 字段）；
  两侧同崩溃且同 PC 才算 match，一崩一不崩是最强反例。
- `candidate_sha256` 必须是实际加载的 candidate 内容哈希。
- 环境缺口分类与补齐规则与 rehost 相同：`missing_environment` 必须补齐，
  应用侧替身逐条记 `assumed_environment`。缺口是 harness 侧问题，不是
  candidate 的错——不要通过篡改比对逻辑绕过。
