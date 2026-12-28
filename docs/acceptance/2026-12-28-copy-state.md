# 深复制使预发布选项从 True 变为 None

2026-12-28 · R-01 · D-310 · 开发实验

**发现并复现了此前漏掉的 packaging 历史问题。** 在 `48a8a069805`，显式将
`Requirement.specifier.prereleases` 设置为 `True` 后，原对象仍为 `True`，深复制得到
的对象变成 `None`。新的状态保存逻辑只保留可打印的要求字符串，丢掉了单独设置的选项。
后续修复 `5c163f5382f` 同时保存字符串和该选项。触发问题使用的是普通对象深复制。

| 版本 | 直接读取 | 从深复制对象读取 |
| --- | --- | --- |
| 引入前 | True | True |
| 引入后 | True | None |
| 修复前 | True | None |
| 修复后 | True | True |

每格独立执行三次，比较返回值摘要。最初的成对探测另有 12 次执行，旧版两种方式一致，
新版只有深复制的执行路径触及变更行且表现发生分歧。初始记录保留的是是否一致，
为核实精确值，在验证修复时一并复核前两个版本。没有修改初始判定。

生成器检查有状态读写方法变动的公开类，在旧版查找构造时创建的子对象、布尔属性设置方法、
旧测试中的字符串构造调用和布尔赋值。独立执行时不复制原测试代码或预期结果。
名称相同不保证语义相同，仍必须核对运行行为与修复原因。9 项专项测试通过。

[D-306 的 225 次开发改动](2026-12-28-sequence-boundaries.md)中，27 次超出检查范围，
197 次没有合适的变更位置，1 次生成调用对。7 个恢复样本使用 [D-309 的独立副本](2026-12-28-shallow-inputs.md)。
该规则受到已知漏报启发。此处只验证了一个历史行为，尚无精确率、重大缺陷召回率或发布结果。

[协议](../../benchmarks/studies/copy-state/protocol.md) ·
[全部记录](evidence/2026-12-28-copy-state/report.json) ·
[复核](evidence/2026-12-28-copy-state/reproduction.json) ·
[摘要](evidence/2026-12-28-copy-state/manifest.json)。
本地复查可运行 `python scripts/corpus/copy_audit.py audit` 与
`python scripts/corpus/copy_confirmation.py audit`。
