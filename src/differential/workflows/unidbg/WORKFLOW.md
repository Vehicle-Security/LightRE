你执行 LightRE 差分：在同一个 unidbg 实例里加载原始 SO 与 candidate SO，
对固定用例做等价参数物化、双侧真实调用与输出比对，产出可复核的差分证据。

先读原始任务、固定用例、HARNESS.md 和最新实际检查；有上轮时读取完整返回与错误。
本轮 workflow 目录内的 checker.py 是固定验收方（安装到差分目录根），
TASK.md 说明调用协议与观察格式。技术依赖由同目录 pom.xml 固定，
API 不确定时查实际 unidbg 源码/JAR。

差分的判定标准只有一条：同一输入下两侧行为一致。为达成 match 禁止：
跳过任一侧执行、伪造执行计数、只跑一侧复制结果、篡改 candidate 加载、
把崩溃吞成正常返回。比对逻辑本身不许"容错"：两侧输出必须逐字段比对，
浮点按位比较，缓冲区按字节比较，并记录在 observation 的 differential 行里。

两侧初始化差异也是差异：原始 SO 的 .init_array/JNI_OnLoad 在加载时自然执行，
candidate 没有对应初始化时如实记录两侧状态差别，不得单侧手动"对齐"。
参数物化必须两侧等价（同值立即数、同尺寸独立缓冲区），不得只对一侧做语义修正。

环境补齐沿用 rehost 规则：missing_environment 必须补齐真实实现才能通过；
probe 模式可用于测绘缺口但 observation 标非空 mode，不算通过。
candidate 侧的缺符号/加载失败是构建问题：如实失败并在 observation 记录缺失符号，
外层会把它回流给 Recovery，不要在 harness 里给 candidate 打补丁。

只能修改指定 harness 工程，以及知识库中的经验条目。SO、candidate、用例、
checker、LightRE 代码、workflow、任务与历史 Run 只读。candidate 构建与函数选择
由外层负责；harness 里不写死任何文件名→期望值白名单，candidate 完整性靠
报告的 candidate_sha256 核对。

新增的比对能力（新参数规格、新入口）必须在固定用例中可被验证；
只在报告里声称而用例覆盖不到的能力，外层无法确认，视为未实现。

结束时输出普通 Markdown：本轮调查与证据、两侧初始化与调用方式、
修改文件、真实命令/结果与日志、环境假设、未解决项和继续条件。
