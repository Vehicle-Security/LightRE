# Rehost 模块设计

目标：对未知 Android ARM64 SO，从零生成可真实运行的 unidbg harness，
以"真实构建+运行+外部检查"的反馈循环逐轮补环境。

## 入口

| 入口 | 路径 | 用途 |
| --- | --- | --- |
| `lightre` 服务（唯一入口） | `lightre/server.py` → `main_workflow.start_workflow` | 静态分析→（可选 Recovery）→自动接续 Rehost；批量 LLM 还原默认关闭（`--recovery` 开启）；Rehost 终态后接差分 |
| 编程接口 | `rehost.workflow` 的 `start` / `resume` / `continue_analysis` / `run_task` | 服务入口的底层实现，供测试与差分等复用执行机制 |

所有入口最终都进 `workflow.run_task()`——它是唯一的执行 Owner。

复用扩展（供 differential 等其他执行形态，机制不变）：
`start()` 接受 `workflow`（任务指令与模板目录）、`main_class`、`candidate`
（随 Run 快照的候选 SO 输入）与 `template_vars`。配置了 candidate 的 harness，
运行命令追加第 4 个参数（Run 内的 candidate.so 路径），manifest 记录
`candidate_sha256`，重放按该 Run 保存的副本核对。

## 分层与文件（自顶向下）

```
workflow.py    编排层：入口（start/resume/continue_analysis）、任务生命周期
               （创建/恢复/受保护基线）、验证与 agent 轮次循环（run_task/_round_loop）
runner.py      执行层：Maven 构建、Java 运行、Run 快照保存、结果比对、SO 身份校验
               （execute_case→_execute_locked；_load_replay 重放校验、_verify 终态门禁）
contract.py    契约层：固定用例/预期/独立 checker 的定义、校验与快照
knowledge.py   知识文件层：单工程 HARNESS.md（ensure_guide/record_check）
               + workspace 级知识库 rehost-knowledge/（directory/summary）
progress.py    只读进展层：Web/API 轮询用，有界读取任务/Run/日志，不取写锁
support.py     通用 Java 支持类安装与升级：识别未定制版本、备份、保留定制
storage.py     基础设施：JSON 读写、harness 关联(association)、写锁、digest，
               以及带日志/超时/取消/进程组清理的子进程执行(execute)
```

依赖方向单向：`workflow → runner → contract/storage/knowledge`。
编排只有一层：workflow.py 既是对外入口也是循环引擎，没有中间转发层。

## 数据与目录

| 路径 | 内容 |
| --- | --- |
| `<workspace>/<so分析目录>/tasks/harness-*/` | 任务状态、轮次 prompt/记录、验证报告 |
| `<workspace>/harnesses/<so>-rehost-*/` | harness 工程（pom.xml、HARNESS.md、src/）——唯一可编辑 Java 代码 |
| `<workspace>/<so分析目录>/runs/<id>/` | 每次真实运行的独立快照与日志 |
| `<workspace>/rehost-knowledge/` | 跨 SO 知识库（详见 [REHOST_KNOWLEDGE.md](REHOST_KNOWLEDGE.md)） |

## 关键约束

- 单写者：`.lightre.lock` + `tasks/.lock` 保证同一时刻只有一个进程推进任务。
- 不可变基线：任务创建时对"任务输入"（task.md、契约、SO、用例）与"执行器代码"
  （rehost 模块）分别做 SHA256 快照。运行中发现任务输入变化就拒绝；
  显式恢复任务时接受执行器升级（`_accept_executor_update`），任务输入仍严格校验。
- observe/expected 双模式：无固定预期时只报告真实观察（observed，不算 passed）；
  有契约时严格比对预期。
- agent 只能改 harness 工程和知识库条目；状态、契约、历史 Run 只读。

## harness 运行策略（probe/strict 双模式，V0.3.5 实战定型）

| 模式 | 未实现调用的行为 | 用途 | 算通过 |
| --- | --- | --- | --- |
| probe | 按完整 JNI 签名与语义提供确定性、类型正确的替身，逐次记录缺口、返回值和依据 | 尽量扩大可达路径，汇总更多缺口供批量修补 | 否（`mode:probe`）|
| strict | fail-fast：第一个未实现即如实失败，完整诊断进下一轮 | 最终交付与验收 | 仍须满足固定契约 |

Probe 优先使用现有证据和实现，未知对象按 JNI descriptor 创建 VM 中的类型占位，
保持相关字段读写、重复获取的服务对象和数组内容一致。它记录替身而不将缺口清零；
类型正确不代表已恢复真实语义，真实业务异常也不能统一当作缺环境吞掉。
替身会影响分支，probe 仅覆盖当前可达路径，不承诺一次发现所有缺口。

新 harness 自动安装通用 ProbeJni 到 `src/main/java/lightre/support/ProbeJni.java`，
仍不包含目标入口、地址或业务代码。恢复、重试和普通验证在 writer 锁内同步支持类：
已知旧版或受管且未改动的版本可自动更新，旧文件按哈希备份到
`.lightre-support-backups/`，版本清单写入 `.lightre-support.json`；目标定制副本保持原样，
在同步结果中标记 `customized`。Run 重放始终使用该 Run 保存的源码，不同步新版本。

`continue_analysis()` 发现已完成/已观察任务有可安全升级的探针时，会恢复同一任务并
重新验证，而不是沿用升级前的结果；取消任务仍保留取消状态，显式重试才继续。
安装到新 wheel/venv 路径时，以内置 unidbg workflow 的身份识别旧任务，保持原任务、
原输入和 harness 关联，接受当前执行器版本后重验。

真实 ARM64 JNI 集成测试还确认：unidbg 可以在 JNI 异常后停止模拟并返回 `-1`，
Java 调用方未必收到异常。因此 harness 必须核对缺口、目标返回语义和实际到达点，
失败也保存 observation，并非零退出。外层不能仅凭 Java 调用无异常确认 native 已完成。

配套语义：API 版本里本不存在的方法按真机语义抛 `NoSuchMethodError`
（"补对了的语义"，记 `assumed_environment`）；请求驱动任意 `input_file`
（新字节码/fuzz 入口，防调包靠请求随行 `input_sha256`，不靠白名单）。
新目标标准流程：probe 测绘 → 缺口汇总去重 → 按族批量建模 → strict 验收；
发现新缺口时继续调查，避免将每个已知缺口拆成独立修复轮次。

## 重构记录

- 2026-11-03：`guide.py` 并入 `knowledge.py`；`association` 从 runner 移到 storage；
  `_target` 更名 `target_info`；晦涩函数更名
  （`repair/_drive/_verify/_create/_protected` →
  `run_task/_round_loop/_check_harness/_new_task/_check_immutable`）。
- 2026-11-03：两层编排合并——`loop.py` 并入 `workflow.py`（入口即循环引擎）；
  `process.py` 并入 `storage.py`。7 文件 → 5 文件。
- 2026-11-03：删除 `workflows/unidbg/PROJECT.md`——"从零实现"与调用协议原本在
  TASK.md、WORKFLOW.md、PROJECT.md 三处重复；协议与 observation 格式统一由 TASK.md
  承载，HARNESS.md 只留通用约定。
