# 版本去重后只有 8 组候选配对

2026-12-28 · E-02 · D-305 · 未运行产品

按事前固定的版本筛查与同仓库配对规则，[试验](2026-12-28-independent-history.md) 的
9 条和[后续](2026-12-28-history-extension.md) 的 50 条复验记录中，49 条的引入点同时
参加过修复筛查，1 条是重复的引入点。另有 1 条没有可用的同项目对照。
**留下 8 组候选配对，覆盖 7 个项目，其中 1 组来自试验，7 组来自后续批次。**
双人独立评审为 0 组。距离至少 120 组、20 个项目的样本门槛仍有明显差距。

[353 个互不重叠的候选对照](2026-12-28-natural-source-controls.md) 中，
113 个和修复或引入版本重叠，8 个用于上述配对，232 个尚未配对。
比较集还涵盖 16,701 个早期材料中的完整标识字符串。该比对不保证排除短标识、同源项目、
等价补丁或未记载的接触。候选配对不能替代独立评审或无缺陷标签。

[协议](../../benchmarks/studies/history-pairing/protocol.md) ·
[汇总](evidence/2026-12-28-history-pairing/report.json) ·
[摘要](evidence/2026-12-28-history-pairing/manifest.json)。
原工作区运行 `python scripts/corpus/history_pairing.py audit` 复核。4 项模拟测试通过。
