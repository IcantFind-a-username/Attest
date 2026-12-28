# 读取生成器返回的前 16 项

2026-12-28 · R-01 · D-317 · 开发诊断

[D-311](2026-12-28-development-policy.md) 的一次失败原因是生成器被创建后没有开始迭代，
函数体未执行。对原有 225 次开发改动、98 个调用采用统一筛选，保留 27 次范围排除。
5 个改动中的 15 个调用对应旧版同步生成器。用原来的字面量参数调用一次，
用 `islice` 读取最多 16 项。对其余 220 个改动没有生成新请求。

9 个调用到达修改行并取得可比观测，在所读前缀内未看到差异。另 6 个调用在基线重复执行时
得到不同的对象表示。三个 packaging 改动返回的标签在对象表示中包含进程内地址。
原有稳定性要求拒绝了这 6 次观测，未删改观测内容。没有新增认证或实际告警。
20 项模拟测试通过。比较前缀无法判定完整序列相同。

[预登记](../../benchmarks/studies/generator-consumption/protocol.md) ·
[结果](evidence/2026-12-28-generator-consumption/report.json) ·
[摘要](evidence/2026-12-28-generator-consumption/manifest.json)。
本机复核命令为 `python -W ignore scripts/corpus/generator_audit.py audit`。
