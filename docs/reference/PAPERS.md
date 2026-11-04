# 参考论文与 LightRE 的对应关系

定位：设计参考。记录每篇论文里**我们采用的思想**与**差异点**；实现前应回到
原文核对细节。不是当前功能清单。研究定位与对标分析（含 CryptoHunt、
SLADE、LenA、Nova 及实验设计草案）见 [RESEARCH_NOTES.md](RESEARCH_NOTES.md)。

## D-Helix: A Generic Decompiler Testing Framework Using Symbolic Differentiation (2021)

**核心方法**：测试反编译器是否保义——对种子程序：编译得二进制 B1 → 反编译
→ 重编译得 B2，对 B1/B2 做符号化 I/O，用符号执行 + SMT 求解器找"使两者
输出不同的输入"（symbolic differentiation）。含内存与函数调用的等价性处理
方法，并给出反编译器错误分类。

**LightRE 采用**：

- 这就是模式 S 的形态：original 与 candidate.so（恢复源码的重编译产物）
  两侧提升后问求解器"∃ 输入使输出/写集不同"——unsat=证明、sat=精确反例。
  D-Helix 验证了"重编译再符号比对"这条路线可行。
- 其内存/调用的等价性处理技术直接映射到模式 S 的 Array 分区与调用三板斧
  （UF/内联/契约）。

**差异**：D-Helix 用生成/种子程序测试反编译器；LightRE 验证的是 LLM/合成
恢复的真实混淆目标，单元含 handler 块，且 S 不收敛时回落动态差分梯队。

## Syntia: Synthesizing the Semantics of Obfuscated Code (NDSS 2017)

**核心方法**：不读代码、按行为恢复语义——采样组件：以随机输入执行目标
基本块（模拟/插桩），记录 I/O 状态变化；合成组件：在表达式 DSL 上做概率
枚举搜索（MCMC 引导）拟合 I/O 样本；应用于 VM handler 的指令语义恢复。

**LightRE 采用**：

- 为 M4 handler（及 M2 译码、M0.5 解密轮）增加**采样+合成**恢复轨道，
  与 LLM 互补：模式 B 的状态注入就是现成的采样器（写 VM 上下文 → 执行 →
  记录状态增量 → 批量随机采样）。
- 合成产物是简单表达式：直接可 SMT 等价校验（天然进模式 S），也可作为
  假设喂给 LLM 恢复 prompt，双向增强。
- 覆盖分工：直线代码/小表达式（解密轮、简单 handler）优先合成——全自动、
  无幻觉；带状态/控制流的复杂 handler 仍走 LLM + 差分。

**差异/局限**：Syntia 恢复的是表达式级语义，不产出带控制流的 C 源码；
有状态 handler（跨调用的 VM 上下文更新）超出其合成范围。LightRE 的验证
不依赖合成产物可读，等价性由 S/动态差分裁定。
