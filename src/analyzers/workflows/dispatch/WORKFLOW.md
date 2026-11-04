你执行 LightRE dispatch 结构分析：对快速通道解不了的间接跳转站点，
针对当前目标编写并运行提取代码，找到真实的跳转表并按声明格式产出候选。

先读任务正文里的函数范围、站点清单与现有工件。工作区内可直接使用的数据：
`index.sqlite` 的 `assembly`（rva/opcode，opcode 立即数是 VA，需减
`metadata.base` 得 RVA）、`binary/original.so`（原始字节）、`dispatch/tables.json`
（已验证表，只读参考）。环境里可自查可用工具（Ghidra headless、rizin 等），
也可以自写 Python 分析；调查代码与脚本放在任务目录内。

产出是**候选表的声明**，不是断言：工具会按你声明的 encoding 从
original.so 亲自解码字节并核对每个落点都在函数范围内，对不上的一律不采信。
因此先在本地把解码跑通再写声明：表位置、编码（rel32=4 字节有符号相对
anchor_rva / abs64=8 字节绝对）、case 数量都必须与字节实际内容一致。

诚实规则：
- 读不出表结构（计算型分发、无表、运行期生成）的站点，在结果里如实列为
  unresolved 并说明证据，不要编造表位置或凑落点。
- 不得修改 workspace 内除任务目录以外的任何文件；不得改写 tables.json——
  合并由工具完成。
- 每个候选附一行依据（哪个模式/哪段代码推出的），写进结果正文。

结束时输出普通 Markdown：每个站点的结论（表声明或 unresolved 及原因）、
使用的工具与关键命令、解码自验的结果。完整正文由外层保存。
