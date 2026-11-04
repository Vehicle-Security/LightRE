# ProbeJni 改进交付记录

日期：2026-11-04。状态：已完成实现、真实 ARM64 执行、旧工程自动升级、
完整回归及 wheel/sdist 安装验证，构建产物已保存。

版本更正（2026-11-04）：本轮初次构建遗漏更新项目版本，下面的 `0.2.0` 文件名
是当时的真实交付记录。现已将项目及锁文件版本同步为 `0.3.0`，页面和 OpenAPI
统一读取安装包元数据；更正后的包保存在 `/work2/lightre-deliveries/v0.3.0-20261104/`。

## 本次范围

- 按完整 JNI 方法/字段 descriptor 创建字符串、数组和 VM 对象，保持常见字段读写、
  重复 getter 与系统服务的对象关系；已有 unidbg 实现优先使用。
- 仅对明确未实现的接口启用 probe 替身，记录签名、位置、参数、返回值、原因和分类；
  strict 不替身，真实错误仍失败。Probe 扩大当前可达路径，不承诺一次覆盖所有环境。
- 新工程自动安装通用支持类；恢复、重试、验证时在 writer 锁内更新未定制旧版并备份，
  定制副本保留。已完成任务安全更新后同任务重验，取消任务不会自动重启，历史 Run 不变。
- 安装路径变化后继续原内置 unidbg 任务，不修改固定输入以迁移执行器。

本轮不实现通用 Android 环境、业务语义还原或双边差分，也未对实际目标承诺缩短到固定轮数。

## 探针与真实执行检查

```bash
uv run --locked python -B -m unittest discover -s tests -p 'test_probe_jni.py' -v
uv run --locked python -B -m unittest discover -s tests -p 'test_probe_native.py' -v
```

已确认 7 项：6 项使用真实 unidbg 0.9.9 API 的 Java 检查，1 项编译 ARM64 JNI SO，
通过真实 Unicorn2 和 Rehost runner 执行。覆盖 descriptor、字段与 receiver 隔离、
strict/真实异常、替身证据、真实 VarArg 系统服务、与 unidbg 内置 Java 行为的兼容性。

ARM64 集成检查中，strict 在首个未实现 JNI 调用停止，记录 1 个缺口并失败；probe
继续到全部检查点（`reached=31`），记录至少 7 个缺口，包括末尾的 JNI 调用。
Probe 运行进程虽正常退出，外层仍将其判为 `mismatch`，`passed=false`、`observed=false`；
源码快照、manifest 和 observation 均保存到独立 Run。

实测还发现：unidbg 可在 JNI 异常后返回 `-1` 而不向 Java 抛异常。集成 harness 因此检查
缺口与目标到达点，失败时先写 observation 再非零退出；正式 workflow 同步此要求。

## 自动升级与安装交付检查

```bash
uv run --locked python -B -m unittest discover -s tests -p 'test_probe_upgrade.py' -v
uv run --locked python -B -m unittest discover -s tests -q
uv build --out-dir /work2/lightre-deliveries/probe-20261104
LIGHTRE_TEST_DIST=/work2/lightre-deliveries/probe-20261104 uv run --locked python -B -m unittest discover -s tests -p test_packaging.py -v
```

自动升级 10 项检查通过，覆盖受管版本、旧版原位备份、定制保留、幂等、写锁排他、
终态重新验证、历史 Run 重放、安装位置变化和取消保留；实际删除旧 workflow 安装目录后，
仍能继续同一任务，固定输入及 harness.json 字节不变。另用原始已发布探针的实际 SHA256
`cf6c3e183bd671f6382d5fdea1b1d26501ddc520b7a9a8fe291a2c6f75a18b0c`
独立确认升级与备份，未仅依赖模拟旧版。

本轮结果：

- Probe 专项共 17 项：6 项 Java API、1 项真实 ARM64 JNI、10 项升级生命周期，全部通过。
- 完整测试集 235 项，跳过 6 项，通过。跳过项是另行显式启用的真实 Recovery 模型检查
  及单独运行的发布包检查；Probe 专项在本机没有跳过。
- 发布包检查 6 项通过。全新虚拟环境安装到含中文、空格、单引号与 `{{TASK}}` 的路径，
  在仓库外使用 `python -I` 执行资源、Probe Java/真实 ARM64/升级生命周期和 Rehost 检查。
- wheel 与 sdist 中的执行器、探针、运行文档和测试夹具均与最终源码逐字节一致。

## 交付产物与生效方式

产物目录：`/work2/lightre-deliveries/probe-20261104/`。

- `lightre-0.2.0-py3-none-any.whl`：安装包。
- `lightre-0.2.0.tar.gz`：源码包，包含 Java/C 集成测试夹具。
- `native-evidence/summary.json`：真实执行摘要；同目录保留目标测试 SO、源码、完整 Run 和日志。
- `tests.log`、`installed-tests.log`、`build.log`：本次验证记录。
- `manifest.json`、`SHA256SUMS`：验证摘要、关键源码和产物哈希。

已有服务加载新版代码并重启后，继续 Rehost 时自动处理未定制工具副本，先备份再重验，
无需手工复制 ProbeJni。定制副本保留并标记 `customized`，由 harness 适配轮次按记录合并；
历史 Run 永远使用原快照。交付验证使用独立测试 SO，没有修改或重启用户正在分析的目标。
