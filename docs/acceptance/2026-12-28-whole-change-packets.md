# 两套独立评审草稿已在本地核验

2026-12-28 · E-02 · D-320

按 [D-303 盲评协议](../../benchmarks/studies/blind-review/protocol.md) 的整份改动初审阶段，
为 [D-305](2026-12-28-history-pairing.md) 和 [D-316](2026-12-28-maintenance-pairing.md)
合计 17 组候选的全部 34 个改动准备两套草稿。每套使用独立的随机顺序和不同的匿名编号。
对照同一版量表和原始 Git 版本，核验了全部 68 份内容及两套清单。
34 个文本差异均能保留完整上下文，未遇到二进制、编码或大小限制。
12 项合成测试通过，连同相邻测试共 36 项通过。

草稿位于原工作区的受限评估目录，尚未分发或指定人员。只使用改动自身的文本和上下文，
不注入分组、后续修复、测试答案、产品输出、原始提交元数据或其他评审者的信息。
原文可能透露所属项目和作者意图。若材料不足，评审应向独立控制方请求上下文或记为未解决。

**现有人工裁决为 0**。后续需由独立控制方核实两名评审者及一名仲裁者的身份和独立性，
保留双方提出的全部问题及整份改动的检查记录，再冻结评审清单。草稿本身没有评估效力。
没有发布告警，真实召回率和精确率均未测得。

[协议](../../benchmarks/studies/whole-change-packets/protocol.md) ·
[汇总](evidence/2026-12-28-whole-change-packets/report.json) ·
[摘要](evidence/2026-12-28-whole-change-packets/manifest.json)。
原工作区可用 `python -W ignore scripts/corpus/whole_change_packets.py audit` 从原版本重新核验。
