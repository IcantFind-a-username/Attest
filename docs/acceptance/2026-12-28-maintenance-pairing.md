# 新增 9 组独立评审候选

2026-12-28 · E-02 · D-316

将 [D-314](2026-12-28-maintenance-repeats.md) 的 25 组复验记录与
[D-315](2026-12-28-maintenance-controls.md) 的 403 个候选对照按同项目匹配。
保留 [D-305](2026-12-28-history-pairing.md) 原始结果。新一轮在配对前排除引入前后任一版本
与 801 个候选修复及其父版本重叠的记录。排除全部既有评估暴露版本和前一来源的项目。
按预先固定的顺序处理，每一组的六个版本在本次入选组内及组间均不得重复。

25 组中，8 组与修复版本重叠，1 组与较早选中的记录共享版本，7 组没有合格的同项目对照。
**配齐 9 组，涉及 7 个项目**。403 个对照中，35 个有重叠，9 个配对，359 个未使用。
另行通过 18 项合成检查。两次重建的配对记录完全一致。

两个来源共 17 组、14 个项目，尚未人工裁决。即便全部通过评审，距离至少 120 组、20 个项目
的最低数量仍差 103 组和 6 个项目。配对结果不能用于宣称真实重大缺陷召回率或告警精确率。

[协议](../../benchmarks/studies/maintenance-pairing/protocol.md) ·
[计数](evidence/2026-12-28-maintenance-pairing/report.json) ·
[摘要](evidence/2026-12-28-maintenance-pairing/manifest.json)。
原工作区用 `python -W ignore scripts/corpus/maintenance_pairing.py audit` 复核。
