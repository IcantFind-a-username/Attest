# Python 真实 PR 的样本重叠检查

2026-12-28 · E-02 准备 · D-289

两个公开数据集共有 **1,041 个不同的 Python PR、49 个仓库**。本次只做元数据检查。
没有调用 Attest、评判严重性或接收任何案例作为真值。两批都保留在开发流程之外。

| 数据集 | Python PR | 仓库 | 与既有 500 例同一 PR | 在历史材料中找到相同完整提交号的 PR |
| --- | ---: | ---: | ---: | ---: |
| [SWRench](https://github.com/ZZR0/SWRench) | 1,000 | 12 | 10 | 41 |
| [ReviewBench](https://github.com/review-bench/ReviewBench) | 41 | 37 | 0 | 0 |

- 既有 PR 中 1 个属于开发集，9 个属于原先保留集。两列重合口径可能交叉，不可相加后剔除。
  SWRench 的 12 个仓库均出现在以前的划分中，357 个 PR 记录了多个提交。必须先查清首次审查时作者提交了什么，
  防止把审查后的修订一起送给工具。
- ReviewBench 的 37 个仓库在基线版本的基准、文档与脚本里均未匹配到完整仓库名。查重没有覆盖别名、
  旧版短哈希、补丁等价或模型预训练。不能据此证明盲测独立性。
- 两个数据集均按版本只读克隆，未检出工作树。ReviewBench 仅读取清单。SWRench 同一行包含备注、差异和标签，
  在独立本地进程内解析后只投影仓库、PR 号和提交标识。未用这些参考标签判断缺陷或正确告警。
  记录只包含计数和摘要，不含被审查代码、作者或判定文本。没有外部写入或付费调用。

基线为 `5ecbdb769ae78cff0a86fb44bde72c6de65fb8b4`。与此前 BugsInPy 和 SWE-bench 各批次保持分离。
这里没有建立额外已确认缺陷、对照或有效告警样本。G-MEASURE-004 和 G-CORPUS-001 仍缺乏独立语义审核与执行证据。
若使用这些候选数据，需在任何产品运行前另行冻结快照、样本、排重规则与审核方案。
回退时停用盘点脚本，保留历史记录与已见标记。

在已固定的本地只读克隆上运行
`python benchmarks/studies/e02-pr-inventory-v1/inventory.py`，两次输出字节一致。

[元数据协议](../../benchmarks/studies/e02-pr-inventory-v1/protocol.md) ·
[计数和数据摘要](evidence/2026-12-28-pr-inventory/report.json) ·
[文件清单](evidence/2026-12-28-pr-inventory/manifest.json)
