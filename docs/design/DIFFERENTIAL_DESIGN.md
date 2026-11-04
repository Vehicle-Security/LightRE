# Differential 模块设计（V0.4）

目标：把 Recovery 产出的 C 源码变成**可证伪**的还原结论——编译成 candidate SO，
与原始 SO 在同一个 unidbg harness 里同输入运行、比对输出；不一致即反例，
反例定向回流 Recovery 修正源码，直到匹配。同时为 fuzz/强制执行提供同一套
执行与反馈管线。

基准真值（已定）：**原始 SO 在 unidbg 中的真实行为**（原实现自比对）。
不依赖真机录制；真机录制是未来增强基准的选项，不是前置条件。
该选择的意义：原始侧的执行由 rehost 已验证的环境承载，环境缺口两侧同场
暴露、同场修复，闭环不引入新的外部依赖。

## 总体循环

```
                 ┌────────────────────────────────────────────────┐
                 │                                                │
  rehost(业务 harness) ──终态 observed/complete──▶ differential 启动
                 │                                                │
                 ▼                                                │
  选择差分函数集（catalog 启发式，固定进契约用例）                    │
                 │                                                │
                 ▼                                                │
  candidate 构建：source/src/*.c → 逐模块 clang 交叉编译 → 链接      │
        │ 构建失败                                                 │
        └──── 反例(编译错误→函数) ──▶ Recovery 定向重分析 ──源码更新──┘
                 │ 构建成功
                 ▼
  差分 harness（独立 rehost 任务，加载 original+candidate）           │
        │ 运行暴露新环境缺口 ──▶ harness 修复轮次（rehost 机制，同一循环内）
        │ 比对不一致 ──▶ 反例(输入+两侧输出) ──▶ Recovery 定向重分析 ──┘
        │ 全部匹配且环境缺口清零
                 ▼
  matched（对当前函数集成立）→ 扩大函数集 / 接入 fuzz 输入生成
```

要点：

- **构建失败也是反例**。Ghidra 原始伪代码不可编译是常态，第一轮差分的产出
  通常就是一批编译反例；这不是异常路径，是闭环的第一步。
- **比对在同一进程内进行**。两侧同一次运行共享时钟、随机源和内存布局，
  天然规避跨构建漂移（曾观察到同一输入在不同 harness 版本下输出哈希漂移）。
- **环境缺口由差分 harness 自己的修复轮次解决**（它本质上是一个 rehost 任务），
  不回灌业务 harness；fuzz 阶段若业务 harness 本身暴露新缺口，走既有的
  rehost 重试（`retry_rehost` / materials）。

## 目录与身份

差分不寄生在分析目录里（那里已有业务 harness 关联），而是在 workspace 根
建一个**平行分析目录**，完全复用 rehost 的目录协议：

```
<workspace>/<sample>-<sha>-diff/
  index.sqlite                  # 分析目录副本（target_info 身份校验用）
  binary/original.so            # 分析目录副本（内容哈希一致）
  harness.json                  # 差分 harness 关联（自己的 harness 工程）
  rehost/<id>/cases.json        # 差分契约用例（创建时固定）
  checker.py                    # 差分 checker（工具安装，harness 外）
  tasks/diff-*/                 # 复用 rehost 任务模型
  runs/<id>/                    # 每次执行的独立快照（含 candidate.so 副本）
  candidates/
    <build-id>/candidate.so     # 每次构建的独立产物 + manifest.json
    current.so                  # 原子替换的当前候选（供运行时读取）
    current.json                # 当前候选 manifest（sources digest 等）
  counterexamples/
    build-<id>.json             # 编译反例（模块→错误→函数 RVA 列表）
    diff-<run-id>.json          # 比对反例（输入+两侧输出）
```

身份规则与 rehost 相同：`index.sqlite` 里的 sha256 与 `binary/original.so`
实际哈希必须一致，运行前校验（`target_info`）。分析目录的 SO 更新后差分目录
视为过期（digest 不匹配即拒绝运行），需重建差分目录。

## 模块分层

```
src/differential/
  workflow.py     编排：rehost 终态门禁、差分目录准备、candidate 构建、
                  差分任务创建/恢复、反例→Recovery 回流、matched 判定
  candidate.py    candidate 构建：逐模块 clang 交叉编译→链接，模块级
                  失败隔离，manifest 与 current 软链（原子替换）
  functions.py    差分函数选择与 name↔RVA 映射（markers 解析 source/src）
  workflows/unidbg/           差分 harness 的 agent 指令与固定资产
    WORKFLOW.md   协议：双库加载、按 RVA 调用原函数、参数物化、观察格式
    TASK.md       任务正文模板（Jinja2）
    checker.py    差分 checker 模板（安装到差分目录，属固定验收方）
```

执行、快照、锁、Run 重放全部复用 `rehost.runner/storage/contract`；
differential 不实现任何构建-运行-留证机制，只做编排与判定。

## 复用 rehost 的三点扩展

1. **workflow 可参数化**：`rehost.workflow.start()` 增加可选 `workflow=`
   参数（默认内置 unidbg WORKFLOW）。差分任务用自己的 WORKFLOW.md，
   任务身份、受保护清单、恢复语义与业务 harness 完全一致。
2. **candidate 作为运行输入**：harness 关联配置新增 `candidate` 字段
   （指向 `candidates/current.so`）。runner 在运行前把它复制进 Run 目录
   （`candidate.so`），作为第 4 个 argv 传给 main class，manifest 记录
   `candidate_sha256`；Run 重放使用该 Run 保存的副本并校验哈希。
   candidate 与 input.bin 同级：都是被验证的输入，不属于可编辑 harness。
3. **checker 承载差分验收**（契约即验收）：checker 的 `validate()` 检查
   观察中的 `differential` 列表——每个用例必须双侧真实执行（各自
   instructions>0）、`match` 全真、`missing_environment` 为空，且报告的
   `candidate_sha256` 与 Run 保存的 candidate 一致。凡 checker 不检查的
   能力都不算验收。

## 差分契约与调用协议

用例在任务创建时固定（函数集是编排方按 catalog 选择的确定性输入，不是
agent 的自由度）：

```json
{"id": "fn-0x76e0", "request": {"rva": "0x76e0", "args": [
    {"kind": "int", "value": 1},
    {"kind": "scratch", "size": 64}]}}
```

- `kind:int` — 立即数（写 x0..x7，最多 8 个）。
- `kind:scratch` — harness 在目标进程分配的零填充缓冲区指针，
  两侧传**相同偏移的各自分配**（互不串扰）。
- 观察格式（observe 契约的差分扩展）：

```json
{"status": "returned", "entry": "差分入口说明", "candidate_sha256": "…",
 "differential": [{"rva": "0x76e0", "args": […],
                   "original": {"return": 0, "instructions": 41},
                   "candidate": {"return": 0, "instructions": 39},
                   "match": true}],
 "missing_environment": [], "assumed_environment": []}
```

- 崩溃/异常同样是观察：`original`/`candidate` 一侧记录 `crash` 与位置，
  checker 判 match=两侧结局一致（同为崩溃且同一 PC 才算匹配；一崩一不崩
  是最强反例）。instructions 计数是"真实执行"的最小门槛，防 harness
  空转谎报；更强的反作弊（hook 校验）留给后续。

## 反例与回流

- **编译反例**：逐模块编译隔离失败；错误文本 + 该模块包含的函数 RVA 列表
  （markers 解析 `@lightre.begin` 的 origins）写入 `counterexamples/`，
  回流 `recovery.jobs.start_task(reader, rvas, comment=反例摘要+文件路径)`。
- **比对反例**：不一致用例的输入、两侧输出、Run 路径写入
  `counterexamples/`，同样定向回流。Recovery 完成一批修正后，编排方重建
  candidate、恢复差分任务再验。
- 回流是**定向、有界**的：一次只反哺差分函数集覆盖的 RVA，不展开成全量
  批量还原（批量 LLM 仍默认关闭）。
- **等待 Recovery**：编排轮询 Recovery 队列空闲（与 rehost 并行不互斥；
  差分目录与业务 harness 各持各的锁）。

## 与 fuzz / 强制执行的接口（F0.2，本版只留接口）

- 字节码 fuzz = 用例生成器：把变异输入放进新的 `input_file` 契约用例
  （request 协议与 `input_sha256` 防调包机制现成），逐批执行差分任务。
  差分 harness 遇到新环境缺口即走自身修复轮次；缺口清单同时进
  `missing_environment`，供 probe 测绘。
- 强制执行（hook 翻转分支）属于 harness 内能力，由 WORKFLOW.md 的
  协议承载（观察里报告 forced 分支记录），编排不感知细节。
- 覆盖饱和判定以差分用例的 instructions/分支记录为输入，F0.2 再定。

## 状态机（编排状态，main-workflow.json 的 differential 节点）

```
waiting_rehost   业务 rehost 未到终态（observed/complete）——先看它是否结束
preparing        建差分目录（副本、函数集、用例）
build_failed     candidate 构建失败，反例已回流 Recovery，等待其空闲
creating         差分 harness 任务创建中/修复轮次中（rehost 任务状态透传）
comparing        差分任务验证运行
mismatch         比对反例已回流 Recovery，等待其空闲
matched          当前函数集全部匹配且环境缺口清零（结论只对该函数集成立）
error            编排自身错误（差分任务内部 error 透传并保留证据路径）
```

`waiting_rehost` 是用户可见的第一站：打开 workspace 就能看到业务 rehost
是否结束、差分卡在哪一步。所有状态都由文件承载，服务重启后 `status()`
从磁盘还原，不依赖内存。

## 非叶函数与路径覆盖（2026-11-04 评审定型）

函数级差分的双库独立模式只适用于**自包含函数**（叶子或小闭包）：candidate
对未恢复函数的引用是未定义符号，跑到一半的调用没法比。非叶函数与深路径
按下列优先级处理，全部排在 F0.2：

1. **混合执行是非叶函数的第一路径**（不是"函数集够大后"的可选项）：
   original 完整加载，hook 被验证函数的入口 RVA 转发到 candidate 实现——
   恢复的最小单位是整函数，**逃逸边界是调用点**：candidate 对未恢复函数的
   UND 符号重定向到 `original_base + rva`（unidbg 加载基址确定）。
   不做函数内部拼接——-O0 恢复代码与原优化代码的栈帧/寄存器布局不同，
   拼接点的假差异会淹没真语义差异；调用点是 ABI 规定的干净边界。
   两种组合模式：**依赖钉死原版**（A 的依赖一律走 original，mismatch 只能
   来自 A 自己，用于单函数验收）与**全链 candidate**（错误级联但验证组合
   行为，用于顶层整体运行）。整体正确性 = 各函数钉死模式过 + 顶层全链过。
   代价：错误会沿调用链级联，失败归因变难，因此仍要求单函数差分先行通过。
2. **依赖闭包**作为补充：从汇编提取 BL/BLR 目标建调用图，差分单位从
   单函数扩成闭包子图，整组恢复、编译、比对；适合关键链路。
3. **stub 替身只能用于探索**：未恢复依赖的确定性桩会污染比对语义，
   不得作为 match 依据（与 probe 模式同哲学）。

路径覆盖的语义边界：`matched ⊨ (函数集 × 输入集)`，覆盖不到的分支差分
没有发言权。当前 checker 只比返回值/崩溃/指令数——candidate 少走一个分支
但终值相同的情况**判不出来**，是已知缺口，F0.2 补三件事：

- fuzz 扩输入（args 变异 + input_file 字节码变异，按分支覆盖增量保留）；
- 强制执行（hook 翻转分支条件，干预实验标 mode，不算自然运行验收）；
- 覆盖差异入反例（分支轨迹不一致本身即 mismatch，不止比终值）。

**巨型 dispatcher（万条指令级 switch）**：差分单元从"函数"扩为"块
（handler）"——request 的 `rva+args` 不假设函数边界，checker 不变；触发
用状态注入（写 VM 上下文后 PC 打到 handler 入口）。handler 边界、入口与
触达统计统一消费 dispatch table 工件 `<分析目录>/dispatch/tables.json`
（确定性提取，工具写/分析只读）。完整工序见
[VM_RECOVERY 巨型 dispatcher 分块工序](../future/VM_RECOVERY.md)。

## 差分的三种执行模式与归因阶梯（2026-11-04 评审定型）

| 模式 | 调用方式 | 输入 | 比对 | 归因 |
| --- | --- | --- | --- | --- |
| **C 入口+增量替换** | 业务入口整链运行，hook 只替换被验证函数（依赖钉死原版） | 字节码语料（真实/`{0}`/变异，input_file 协议） | 入口输出、输出缓冲、执行轨迹（handler 序列/分支）、崩溃语义 | 整链只有它一个变量，mismatch 即它错 |
| **A 函数隔离** | 双库独立加载，original 按基址+RVA、candidate 按符号 | 物化参数（int/scratch 装语料） | 返回值、scratch 缓冲区字节、instructions、崩溃 PC | 天然隔离 |
| **B 状态注入** | 写 VM 上下文（含解密状态）后 PC 打到块入口 | VM 状态快照（probe 采集+合成） | 状态变更、vpc 推进 | 天然隔离 |

工作流闭环：A/B 单元验收 → C 集成验收；C 失败且多函数被替换时逐个放回
原版二分（每次只换一个，归因始终干净）。入口级不等全部恢复——**入口 +
增量替换从有第一个已验证函数起就能跑**；模式 C 的替换 hook 与非叶函数的
调用点逃逸（UND 重定向原实现）是同一机制。DG 实操顺序：M0.5 解密层用
模式 A（比对解密产物字节）+ C（替换后真实字节码整链跑）→ M1/M2 解码块
用 B → M3/M4 handler 用 B 单元验收 + C 集成验收（见
[VM_RECOVERY](../future/VM_RECOVERY.md) 的 M0.5 与分块工序）。

### 替换机制与组合等价（2026-11-04 评审定型）

**candidate 是稀疏且渐胖的**：任意时刻只含已恢复的函数，未恢复函数不进
candidate 也不需要进——UND 符号链接放行（`-shared` 默认），加载时重定向表
指回 `original_base + rva`。"没逆完"是 candidate 的常态而非编译障碍：
M0.5 时 candidate 只有解密函数（模式 C 里 dispatcher 等其余全跑原机器码）；
dispatcher 按 handler 块渐进进入，骨架最后还原时才重组成 switch；UND 清零
的自洽 candidate 是 V0.6 终点形态。编译单元因此是**函数/块**（各一个 .c），
不是 Ghidra 分组模块——一个未恢复的大函数没有资格挡住已恢复的函数。

**替换不 patch 原 SO**：candidate 独立编译为独立 .so（未恢复依赖全 UND
导入），加载为独立模块；替换 = unidbg 运行时 hook 在 PC 到达 F 入口时把
PC 设为 candidate 符号地址。入口重定向 ABI 天然干净：参数已在 x0-x7、
LR 是原调用者返回地址，candidate `ret` 即回原链——零 trampoline、零字节
修改。静态 relink 只属于最终交付（V0.6）。风险如实记录：PAC/BTI 签名
纪律差异，编译开关对齐或经 unidbg 实测确认。

**数据只有一份**：candidate 的 extern 数据对象（全局/表/字符串）与未恢复
函数一样，加载后重定位改写指向 `original_base + rva`（函数与数据共用一张
重定向表，来源 = workspace 静态符号 ∪ dispatch/tables.json）。恢复产物
禁止自造全局副本——checker 校验 candidate 动态符号表不得定义 original
已有的数据符号。

**单元验收比对面 = 写集等价**：只比返回值+缓冲区不构成组合正确的归纳
基础。unidbg 内存写 hook 记录 (地址, 值) 序列，基址相对化后比对两侧写集
（写没写/写到哪/写了什么）：struct 布局猜错（写到不同偏移）直接暴露。
每个函数是"全状态→全状态"的等价变换时，组合按归纳成立；非 ABI 隐性
契约（非标准寄存器约定等）由模式 C 组合验收兜底。写集比对是 F0.2 的
checker 扩展项。

- 不做 UI 差分面板（API 先行 `/api/differential`，面板随 F0.3）。
- 不做覆盖引导 fuzz 与强制执行的实现（F0.2）。
- 不做真机录制基准（可选增强，另行立项）。
- 不做函数集自动扩张策略（matched 后扩集是 F0.2，本版函数集固定）。
