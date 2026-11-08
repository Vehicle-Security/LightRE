# V0.4：可复现差分闭环与 DG 有界垂直切片

目标一句话：把“恢复 → 编译 → 与原实现比对 → 反例留证/定向修复”的闭环
在真实 VM 保护 SO（DG）上做成可复现工具，并交付一个范围、输入和证据都固定的
DG 垂直切片。V0.4 不宣称完整还原 minilua、完整恢复 VM 或去除 dispatcher。
完整方法见 [VM_PLAYBOOK](../../future/VM_PLAYBOOK.md)。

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

平坦化、handler 批量语义和 MBA 在 V0.4 只保留调查接口与证据边界；状态注入、
写集比对和 SMT/符号等价（模式 S）分别进入 V0.5/V0.6，不作为本版完成条件。

## V0.4 站点（按序，每站独立可验收）

| 站 | 内容 | 性质 | 验收 |
| --- | --- | --- | --- |
| D1 编译单元解耦 | candidate 按函数/块抽合成编译单元；未恢复函数不阻塞已选单元 | 确定性 | DG 选定函数可独立构建；真实符号/依赖缺口必须留证 |
| D2 Recovery 内环编译验收 | 发布候选后立即试编译，错误原文回到同一任务谱系 | 工具改动 | 单测 + 至少一份 DG 反例材料；不把提交数当修复成功数 |
| D3 有界差分闭环 | 固定选定函数和输入，双边执行、独立 checker、反例保存和定向回流 | agent/工具 | DG 形成“matched 或明确 mismatch → 证据 → 定向任务”的可复现记录 |
| D4 增量替换（模式 C） | candidate UND 重定向、Run 快照和哈希校验 | 协议+工具 | 至少一个真实非叶依赖完成构建/加载核对；未解析函数或数据符号不得隐藏 |
| D5 dispatch 结构证据 | 提取表、站点和 handler 清单，保留 unresolved | 确定性+agent | DG 工件可重建并核对；不要求本版覆盖所有站点 |
| D6 解密层条件探测 | 产出有证据的 `decrypt/probe.json`：identity/encrypted/unknown 三态 | agent | identity 可留档跳过；encrypted 才进入一块 A+C 验收；unknown 不得冒充无加密 |

依赖：D1→D3→D4→D6 主线；D2 随时并入（修 D3 过程中发现的恢复问题）；
D5 独立（D6 之后 V0.5 handler 批量还原的入口）。

## V0.4 验收标准（2026-11-07 重写）

验收对象是 DG 的一个固定、可复现垂直切片；minilua 只作为后续异构目标和回归
材料，不把整个 minilua 的恢复比例当作 V0.4 指标。

| 检查项 | 标准 |
| --- | --- |
| 工具闭环 | D1–D4 的编译、双边执行、checker、反例和任务交接可从快照重放 |
| DG 有界差分切片 | 固定 3 个函数/固定输入：至少 2 个 matched；mismatch 必须保存两侧观察、输入和回流任务，不能被标成通过 |
| DG dispatch 结构 | `tables.json` 保存已解析表/handler、unresolved 站点和来源；本版不宣称全图或语义重组 |
| DG 解密探测 | `decrypt/probe.json` 有非空证据和 identity/encrypted/unknown 结论；encrypted 时至少一块 A+C 通过 |
| 运行回归 | DG 4 个固定字节码用例原实现 4/4 observed、环境缺口为空、输出与基线一致 |
| 工程质量 | 相关单测、发布资源检查和 DG 复现实验通过；实验耗时、调用次数和失败项留档 |

以下指标不再作为 V0.4 验收条件：minilua 95% 候选覆盖、80% 全函数差分通过、
全 VM 人可读源码、handler 批量恢复、dispatcher 重组和全输入行为等价。

## 明确不做（V0.5+）

- handler 批量还原、状态注入（模式 B）、写集比对 —— V0.5
- SMT/MBA 化简、符号等价（模式 S）、采样+合成轨道 —— V0.5
- dispatcher 骨架还原与 switch 重组、逻辑控制流、业务交付 —— V0.6
- fuzz 用例生成器、UI 差分面板 —— V0.5+

## DG 复核基线（2026-11-07）

- 已有隔离 DG 回归材料显示：4 个固定字节码原实现均 observed、环境缺口为空、
  输出与基线一致；固定差分切片为 2 matched + 1 mismatch。
- `dispatch/tables.json` 可复核为 4 表 / 47 handler 入口；另有 6 个站点
  unresolved，按新口径保留为明确缺口，不冒充全图。
- D6 在现有材料中仍缺少 DG 的 `decrypt/probe.json`，所以 V0.4 当前仍未完成；
  本计划改写的是验收范围，不是把未完成项标成通过。
- 复核材料：`../lightre-deliveries/v0.4-audit-20261104/`；本轮新增结果应放在
  同一交付目录的后续快照或新的日期目录，不写入仓库 `benchmarks/`。
