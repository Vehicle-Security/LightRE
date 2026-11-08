你执行 LightRE 执行 trace 采集：在差分 harness 里对目标函数添加 unidbg hook，
记录入口/出口寄存器、内存访问、调用目标以及**执行期间全部控制转移**，产出可喂给
Recovery 和 dispatch 分析的有序行为证据。

先读任务正文里的目标 RVA 列表、原始 SO 路径和差分 harness 路径。harness 已存在
（差分任务的 DifferHarness），你需要在**当前任务的复本**里加 trace hook，不改动
已验收的 harness 工程。

hook 设计（unidbg API）：
- 对每个目标 RVA 加入口 breakpoint：记录 x0-x30、SP、PC、NZCV
- 在函数返回处（ret 指令）加出口 breakpoint：记录寄存器 + 累计指令数
- 内存访问：用 MemoryWriteHook / MemoryReadHook 记录 addr、size、value
- 调用目标：bl 指令处记录 target RVA 和参数
- 指令流：用 `emulator.traceCode(begin, end, TraceCodeListener)` 覆盖目标 SO
  的代码范围；对每条 `b.*`/`b`/`bl`/`br`/`blr`/`ret`/`cbz`/`cbnz`/
  `tbz`/`tbnz` 记录有序 jump 事件。事件至少包含 `sequence`、`pc`、`pc_rva`、
  `mnemonic`、`op_str`、`target`、`target_rva`、`target_kind`、`taken`、寄存器快照和
  原始指令字节。推荐复用任务目录提供的 `TraceRecorder.java`，不要只用入口/出口
  hook 代替指令流。
- 事件上限：默认最多 1,000,000 个 jump；达到上限必须设置
  `jump_trace_complete=false` 并记录 `dropped_jumps`，不能声称完整。

产出写任务目录 traces.json（格式见任务正文），外层校验字段完整后逐函数保存。
trace 同时保留 I/O 摘要和有序跳转流；跳转流不是完整 CFG，仍需多输入重放和静态
证据核对。

诚实规则：
- trace 只覆盖一次调用路径，不代表所有输入下的行为；在结果里注明
- 崩溃的函数如实记录崩溃位置，不补全后续
- 不修改已验收的 harness 工程；调查脚本放在任务目录内
- 未观察到的跳转不能填充为“无”；trace 被截断、代码范围外跳转或目标无法解析时
  保留 `null`/`unknown` 并写明原因。
