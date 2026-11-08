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

增量替换（模式 C，candidate 有未恢复依赖时必须启用）：Run 目录另含
`candidate-redirects.json`（candidate 的 UND 符号名 → original RVA，JSON 对象；
RVA 为十进制整数或 `0x` 十六进制字符串）。candidate 的 UND 里有 Ghidra 自动名
（`FUN_/fcn_/sub_/DAT_/PTR_/LAB_`）与恢复改名单靠名字无法在 candidate 内解析，
它们只有一份真身在 original——harness 必须在加载 original 后、加载 candidate 前，
对每条映射调用 `originalModule.registerSymbol(name, originalModule.base + rva)`，
让 unidbg 在解析 candidate 的 UND 重定位时把它们指向 original 的实现/数据。
不得把 UND 符号当作 candidate 构建失败（不进 `candidate_build_issues`，不退出非零）；
解析后仍剩余的 UND 记入 `assumed_environment`，由运行时如实暴露。
崩溃/故障 PC 归一化到 RVA 时，candidate 可能经重定向跳进 original 代码并在那里崩溃，
此时 PC 落在 original 模块——先按 `currentBase`（当前执行模块基址）归一化，若结果
不合理（负或过大）再按 `originalBase` 归一化，取落在 SO 尺寸内的那个。两侧同崩且
归一化后同 RVA 才算 match。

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
