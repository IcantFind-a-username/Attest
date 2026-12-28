# 15 次惰性调用全部取得可比的文本前缀

2026-12-28 · R-01 · D-318 · 开发诊断

以 [D-317](2026-12-28-generator-consumption.md) 原来的 225 次开发改动为输入，
对相同的 5 次改动和 15 个调用全部重跑。依次观察前 16 项的类型名称和公开字符串转换。
事先固定观测方式，保留前次不稳定的记录。20 项基础测试、4 项新测试和 23 项旧版用法测试通过。

**15 次调用均执行到改动，所观察的前缀均相同。** 其中 6 次过去未能稳定比较的调用现在可比。
字符串转换可能合并不同对象，前缀后的行为也未知。没有新增认证，不能从可比较数推算召回率。
本轮未改动产品、稳定性检查、隔离、发布或认证策略。

[预登记](../../benchmarks/studies/generator-values/protocol.md) ·
[结果](evidence/2026-12-28-generator-values/report.json) ·
[摘要](evidence/2026-12-28-generator-values/manifest.json)。
本机复核命令为 `python -W ignore scripts/corpus/generator_values.py audit`。
