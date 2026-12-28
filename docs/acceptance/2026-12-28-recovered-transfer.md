# 冻结的审查器漏掉了全部 7 个历史引入点

2026-12-28 · D-304 · 开发集 · [预登记](../../benchmarks/studies/recovered-transfer/protocol.md)

**7 个引入点中 0 个取得凭证。** 没有发生修复复核，也没有可以裁决的实际告警。
这些项目已有开发接触，4 个引入提交在此前历史筛查中出现过，不能当作独立验收。
此处只报告这个版本在七个候选上的表现，与早期开发回放分列。

| 旧库 | 历史问题涉及的行为 | 结果 |
| --- | --- | --- |
| attrs | 子类的对象表示 | 无调用 |
| click | 帮助文字的空行 | 无调用 |
| click | 上下文对象传递 | 选到了另一个函数，行为一致 |
| more-itertools | 惰性长度检查的计数 | 无调用 |
| packaging | 版本说明符相等性 | 选到了另一个函数，两次旧版观测不可用 |
| packaging | 序列化后预发布设置的保留 | 无调用 |
| packaging | 解释器标签 | 两次旧版观测不可用 |

先完成 [D-302](2026-12-28-history-recovery.md) 的四态复验，再从
`5ecbdb7` 和本地 D-294 差异文件恢复当时的源码。差异文件 SHA-256 为
`db6afc623548ec99be5a7a1a506ca25ae814626460aa0ad0395e1827d2d08ffc`。
核对原研究的十个源码摘要以及整份运行快照。每个案例的检测进程只接收旧版和新版两个
原始提交及其目录树，不提供额外父分支、未来修复或判定答案。原版生成 5 次请求，全部在原有
基础镜像执行，只有一次得到了可比较的观测。结果及复核清单两次读取一致，随后才检查个案。
这项实验没有调整认证、隔离、发布或默认审查设置。另有 8 项模拟测试通过。

原工作区执行 `python scripts/corpus/transfer_replay.py --controller audit`
和 `python scripts/corpus/transfer_repairs.py audit`，对照[检测记录](evidence/2026-12-28-recovered-transfer/report.json)、
[复核清单](evidence/2026-12-28-recovered-transfer/repairs.json)与[摘要](evidence/2026-12-28-recovered-transfer/manifest.json)。
