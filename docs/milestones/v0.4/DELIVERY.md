# V0.4 交付记录（开发中）

按项目规则：开发测试不算正式验收，正式验收由用户执行；本页只记录可复核证据。

## 差分闭环首轮实战（2026-11-04，DG 真实工作区）

环境：`/tmp/dg-workspace/libdC6BDAE49562F-d65f`（rehost 任务
`harness-20261104T012210-803093ec` 已终态 observed）；差分目录
`/tmp/dg-workspace/libdC6BDAE49562F-d65f-diff`。

初始函数集（catalog 启发式前 3 个，全部位于 text.c 模块）：
`0x76e0` `0x76f4` `0x7720`。

| 轮次 | candidate 构建 | 反例归因（text.c） | Recovery 任务 | 结果 |
| --- | --- | --- | --- | --- |
| 1 | 21 模块全失败（Ghidra 伪代码不可编译） | 7 RVA | `20261104T071649-4fd7c904` | complete 7/7 |
| 2 | text.c 仍失败 | 1 RVA（0x7a20：undefined8/4 类型） | `20261104T072624-a539f44a` | complete 1/1 |
| 3 | 0x7a20 已修，暴露后续错误 | 1 RVA（0x7aa0：byte/bool 类型） | `20261104T072815-535bd5dc` | complete 1/1 |
| 4 | 加 `-ferror-limit=0` 后全量归因：8840 个级联错误收敛到 2 个根因函数（0xa520/0xa540：模型重建 AES 用了 NEON 内建但缺声明） | 2 RVA | `20261104T073213-292e62f6` | complete |
| 5 | 同样 NEON 错误（当轮 knowledge 未带错误原文） | 2 RVA | `20261104T075010-25da414a` | partial |
| 6 | 同样错误；本轮起反例带错误原文 | 2 RVA | `20261104T081022-c7932ade` | complete |
| 7 | 同样错误原文一字不差；不收敛 | 3 RVA | `20261104T081551-ec289d72` | complete |

**2026-11-04 用户叫停**：AES 连续 4 轮未收敛，判定方法有缺陷，停止自动回流。
复盘结论（三条方法缺陷，对应三条修正，未实施）：

1. **编译验收不在 Recovery 内环**：错误经 knowledge note 跨任务慢反馈，新任务
   是"重写大函数"而非"修这个错误"，随机游走。修正：定向任务生成后立即试编译，
   错误直接回给同一 codex 会话（rehost 式修复轮）。
2. **编译单元错绑 Ghidra 模块**：text.c 含 AES 大函数，一个不编译全模块报废，
   选中的 3 个小函数永远进不了 candidate。修正：按选中函数抽合成编译单元
   （每函数一 .c + 链接期 UND 放行），Ghidra 分组不再是编译单元。
3. **未恢复依赖的错误处理指引**：模型发明了二进制中不存在的外部函数
   （NEON_aese）。修正：未恢复依赖一律声明 extern 导入（运行时重定向原实现），
   禁止发明外部符号；AES 轮函数用内联实现。

已验证的机制（均有文件证据，路径见上表涉及的目录）：

- **门禁**：差分在 rehost observed 后才启动；未到终态时状态 `waiting_rehost`。
- **有界回流**：首轮只回灌选中模块（text.c）的 7 个归因 RVA，其余 20 个失败
  模块不动（反例文件 `counterexamples/build-*.json` 可核对）。
- **反例进 prompt**：每函数 knowledge 追加 `### 差分反例（build-<id>）`，
  批次 prompt 中逐函数可见（batch-0000.prompt.md 核对过）。
- **收敛性**：7 → 1 → 1 → 2（根因级联），不是同错误空转；`-ferror-limit=0`
  修复后单轮全量归因，避免 clang 默认 20 个错误上限导致的逐轮挤牙膏。
- **回归**：`python -m unittest discover` 245 项全绿（含 10 项差分新测）。

首站两项遗留（链接成功进 candidate、差分 harness 双边 matched）已在 D 站
落地中完成，见下节。

## D 站落地证据（2026-11-04 第二轮）

| 站 | 证据 |
| --- | --- |
| D1 | candidate 构建 `ok=true`，3 函数符号进 candidate.so；`manifest.units` 每函数一单元；AES 未恢复不再阻塞（单测 `test_unrecovered_function_in_same_module_does_not_block`） |
| D2 | `recovery/jobs._compile_followup`：任务完成即试编译→错误原文进 knowledge（`### 编译反例`）→同谱系跟进批；单测验证 BAD 代码跟进、好代码零打扰、submit 失败降级 |
| D3 | 差分任务 `harness-20261104T103750-8e54877a`：agent 生成 DifferHarness，3 用例双边执行，`0x76e0`/`0x76f4` matched，`0x7720` mismatch（原版 8 指令崩于 0x7768 vs 恢复版 27 指令崩于 0x109a0）→ `counterexamples/diff-…json` → 定向任务 `20261104T111503-0c155b84` |
| D4 | candidate manifest `redirects`（UND→original RVA）+ runner 快照 `candidate-redirects.json`（哈希入 manifest，重放篡改拒绝，单测 `CandidateRedirectTests`）；hook 协议进差分 TASK.md |
| D5 | 快速通道 DG 实测 4 表 / 47 handler（`dispatch/tables.json`）；agent 层 `dispatch_task.resolve`：候选声明必须过工具重解码核验（`validate_candidate`），单测含越界拒绝 |
| D6 | `decrypt_task.probe` + workflows/decrypt：结论 schema 校验、证据非空强制；无证据结论被拒（单测） |
