# V0.4：差分闭环可用，还原第一块

目标一句话：把"恢复 → 编译 → 与原实现比对 → 反例修复"的闭环在真实
VM 保护 SO（DG）上做可靠，并交付 VM 链条上第一块可验证的还原成果
（字节码解密层）。完整方法见 [VM_PLAYBOOK](../../future/VM_PLAYBOOK.md)。

## 整体方案（最简有效路线）

一个核心循环打所有目标（解密层、译码、handler 全是它的实例）：

```
选定还原单元（函数/块） → LLM 恢复 → 编译进稀疏 candidate（未恢复依赖 UND）
  → 与原实现比对（A 单元隔离 / C 入口增量替换） → 反例定向修复 → 循环
```

支撑机制三个：
- **稀疏 candidate**：只编译已恢复单元，恢复进度与验证能力解耦；
- **确定性结构工件**（dispatch/tables.json）：47K dispatcher 的 handler 地图，
  工具产、只读、模型不猜结构；
- **顺序**：先解密层（M0.5）再取指译码（M1/M2）再 handler（M3/M4）——
  先逆到 VM 读的明文流，后面全部建立在明文上。

平坦化/MBA 在 V0.4 不单独处理：它们藏在 handler 内部，随 handler 还原
被差分消化；专门的 SMT 化简/符号等价（模式 S）属 V0.5。

## V0.4 站点（按序，每站独立可验收）

| 站 | 内容 | 性质 | 验收 |
| --- | --- | --- | --- |
| ✅ D1 编译单元解耦 | candidate 按函数/块抽合成编译单元（不再绑 Ghidra 模块）；一个未恢复函数不再挡住别人 | 确定性 | ✅ DG 实测 3 函数符号进入 candidate.so（7.4KB）；单测 |
| ✅ D2 Recovery 内环编译验收 | 任务完成后立即试编译发布过的函数，错误原文进 knowledge 并提交同谱系跟进批（`LIGHTRE_COMPILE_CHECK` 可关，只做一层跟进防 ping-pong）；submit 失败降级不拖垮任务 | 工具改动 | ✅ 单测：坏代码即时跟进批 + knowledge 反例、好代码零打扰 |
| ✅ D3 差分 harness 首个真实验收 | agent 生成 DifferHarness 并走完契约 | agent | ✅ **超额**：3 用例双边执行，2 matched + 1 真反例（0x7720 两侧崩溃点不同），反例自动回流修复中 |
| ✅ D4 增量替换（模式 C） | candidate 构建产出 `redirects`（UND→original RVA）；runner 随 Run 快照 `candidate-redirects.json` 并哈希校验（重放篡改拒绝）；hook 协议写入 TASK.md | 协议+工具 | ✅ 单测：redirect 生成 + Run 快照 + 重放防篡改；harness 侧 hook 由 agent 按协议实现 |
| ✅ D5 dispatch 表提取（双层） | 快速通道（编译器 switch idiom）+ agent 动态生成检测代码（解不了的站点）；工具按 encoding 从 original.so 重解码核对落点才采信 | 确定性+agent | ✅ DG 47K 函数：4 表 / 47 handler 入口（快速通道），6 站点留 agent 攻坚；单测 |
| ✅ D6 解密层探测（机制） | 探测-条件：agent 调查（动态对比优先）产出 `decrypt/probe.json`，工具验 schema 与证据非空；无加密则恒等跳过，有加密才进入恢复+模式 A/C 验收 | agent | ✅ 机制+单测落地；DG 真实探测待跑（结论留档后按条件分流） |

依赖：D1→D3→D4→D6 主线；D2 随时并入（修 D3 过程中发现的恢复问题）；
D5 独立（D6 之后 V0.5 handler 批量还原的入口）。

## V0.4 验收标准

| 检查项 | 标准 |
| --- | --- |
| 差分闭环 | D1–D4 全部落地；DG 上函数级 matched 成立 |
| 第一块还原 | D6：有加密样本解密层通过 A + C 双重验收；无加密样本探测结论留档 |
| 结构地图 | D5：47K 函数的 tables.json 产出且抽样核对 |
| 反例管理 | 错误原文自包含、有界回流、同签名熔断（已实现，D2 收口） |
| 回归 | 全部测试绿；4 字节码用例不退化 |

## 明确不做（V0.5+）

- handler 批量还原、状态注入（模式 B）、写集比对 —— V0.5
- SMT/MBA 化简、符号等价（模式 S）、采样+合成轨道 —— V0.5
- dispatcher 骨架还原与 switch 重组、逻辑控制流、业务交付 —— V0.6
- fuzz 用例生成器、UI 差分面板 —— V0.5

## 现状（2026-11-04 第二轮）

- D1–D6 机制全部落地，276 项测试全绿（较 V0.3.5 基线 +58，含差分 12、
  dispatch 5、编译验收 2、解密探测 2、重定向快照 1 等）。
- DG 实测：差分闭环首通（2 matched + 1 真反例回流修复中）；47K 函数
  快速通道 4 表 / 47 handler；D6 真实探测与 mismatch 修复轮在跑。
- 遗留到 V0.4 收尾：DG 上 D6 探测结论留档（跑 probe）；0x7720 修复轮
  终态；agent 攻坚剩余 6 个 dispatch 站点（dispatch_task.resolve）。
- Recovery 队列曾暂停，已随修复轮恢复。
