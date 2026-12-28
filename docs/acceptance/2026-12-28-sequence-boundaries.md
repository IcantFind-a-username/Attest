# 空序列检查复现一次真实分歧，仍然弃权

2026-12-28 · R-01 · D-306 · 已知案例指导的开发实验

**225 次改动中生成 1 次新调用，0 次通过认证。** 合并 D-294 的 220 次和 D-304 的 7 次，
后者有两次与额外样本重叠。18 个已知引入点全部保留，未将旧策略的结果相加。
27 次不在检查范围，197 次没有候选，1 次调用有稳定分歧。没有实际告警，精确率不可估计。

- 规则检查新增的首尾元素读取，在旧接口和一次本地辅助调用中追溯到序列参数。根据旧版类型标注或
  字符串操作尝试空字面量。初版遍历先覆盖赋值目标，225 次均无候选。增加失败测试并改为先读右侧后，
  重新扫描同一批次。两份清单均保留。20 项测试通过。
- Click 的 `c2c2bacddc1` 新增缩进处理步骤。旧的公开换行函数收到空文本，三次基线记录和
  三次回放均为空字符串。新版从零行中读取第一行，三次均抛出 IndexError。提交修改触达成立。
  现有意图检查不能从测试中辨认出有旧版契约支持的被拒输入，没有签发凭证。
- 在检测结束后额外核查该弃权。按原始观测生成相同的回放，在同一镜像上运行。维护者修复
  `4e519da58ac` 前 3 次 IndexError，修复后 3 次通过。修复将直接索引换为切片。
  这项事后诊断仅确认触发原因，没有向检测器提供修复，也没有改变弃权或计为召回。

[方法与计划](../../benchmarks/studies/sequence-boundaries/protocol.md) ·
[执行](evidence/2026-12-28-sequence-boundaries/report.json) ·
[事后诊断](evidence/2026-12-28-sequence-boundaries/diagnostic.json) ·
[摘要](evidence/2026-12-28-sequence-boundaries/manifest.json)。
在本机私有记录中分别用 `python scripts/corpus/sequence_audit.py audit` 和
`python scripts/corpus/sequence_diagnostic.py audit` 复查。未调整产品、认证或发布。
