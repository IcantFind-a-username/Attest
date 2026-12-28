# 深复制检查进入私有成对审查

2026-12-28 · D-312 · R-01 · 有开发接触的历史数据

在普通运行环境中，225 个开发改动里有 1 个进入新检查。27 个在范围外，197 个没有适用位置。
12 次隔离执行在 packaging 的同一案例上复现了 [D-310](2026-12-28-copy-state.md) 的问题。
直接读取时保留了显式设置的布尔值。旧版深复制也保留了这个值，新版副本丢失了设置。
同一案例只计一次。[D-311](2026-12-28-development-policy.md) 的意图检查已经对此弃权。

使用 `attest review --base HEAD^ --relations only` 或 `--relations shadow` 时，
旧版测试需要分别提供可确认的构造调用和公开属性赋值。检查会验证两个版本的直接读取均符合赋值，
并且只用已有检查后的剩余配额。缺少合适调用、对象状态不确定或触达不足均保留为未比较。
省略该选项即可关闭。没有放宽认证，也不会由此产生作者可见的报告。

专项 120 项、相邻 189 项通过。全库六组共 2,971 项通过，两组专项数字已包含在全库内。
认证与执行合计覆盖率 93%，审查模块 89%，新增状态检查 89%。未更改默认策略和审核权限。
这批数据无法衡量真实召回率和实际告警精确率。

[预登记](../../benchmarks/studies/state-pairs/protocol.md) ·
[结果](evidence/2026-12-28-state-pairs/report.json) ·
[摘要](evidence/2026-12-28-state-pairs/manifest.json)。
原工作区可用 `python -W ignore scripts/corpus/state_pair_audit.py audit` 复核。
