# 新来源中的 403 个对照候选

2026-12-28 · E-02 · D-315

从 [D-313](2026-12-28-maintenance-window.md) 独立选取全部 3,183 个含实现变更、
未识别到测试变更的提交。按项目和摘要固定顺序，沿用 [D-301](2026-12-28-natural-source-controls.md)
的六个月时限、全部文件新增行保留条件和截止时间。两次全量计算逐条一致。

| 首个筛选结果 | 提交数 |
| --- | ---: |
| 合并提交 | 585 |
| 无法完成追踪 | 5 |
| 距截止时间不足六个月 | 244 |
| 无新增文本行 | 40 |
| 后续修改涉及新增行或文件 | 1,852 |
| 目标模块没有可确认的新增行 | 3 |
| 满足候选条件 | 454 |

去除共享版本的 51 个提交对后，保留 **403 个候选，分布在 51 个项目中**。
新增行未被修改也可能有缺陷。配对前仍须检查与修复及引入版本的重叠。
尚无人工作出的无缺陷判定，未对这些提交运行审查器，也没有测得误报率。

[预登记](../../benchmarks/studies/maintenance-controls/protocol.md) ·
[结果](evidence/2026-12-28-maintenance-controls/report.json) ·
[摘要](evidence/2026-12-28-maintenance-controls/manifest.json)。
原工作区可用 `python -W ignore scripts/corpus/maintenance_controls.py recheck` 复算。
