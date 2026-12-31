# Acceptance evidence

[`evolution-gates.md`](evolution-gates.md) is normative: it defines what must be measured
and what language a passing result permits. Other files in this directory are dated evidence
from particular code, configuration, fixtures, and environments. A report never changes a
gate.

## Existing reports

- [`2026-08-30-evolution-scaffold.md`](2026-08-30-evolution-scaffold.md) — F-00 /
  `G-DOC-001` construction-scaffold acceptance.
- [`2026-08-30-m02-validation-receipts.md`](2026-08-30-m02-validation-receipts.md) —
  M-02 receipt evidence/authority implementation; `G-MEASURE-002` and `G-CODE-002`
  passed on that branch, while the report remains retained `BLOCKED BY EVIDENCE`
  historical evidence for its then-failing `G-CODE-001` run.
- [`2026-08-31-m03-role-revalidation.md`](2026-08-31-m03-role-revalidation.md) — M-03 /
  `G-CODE-001` / `G-MEASURE-003` immutable paid-call role revalidation; supersedes,
  but does not erase, the explicitly INVALIDATED historical M-03 reports.
- [`2026-08-31-m02-m03-integration-revalidation.md`](2026-08-31-m02-m03-integration-revalidation.md)
  — accepted M-02/M-03 integration at `14a57fb`, including fresh Python 3.11/3.12
  `G-CODE-001`, `G-CODE-002`, `G-MEASURE-002`, and M-03 regression evidence; it preserves
  the original M-02 BLOCKED report and, at that observation, records M-01 as the remaining
  Phase 0 handoff.
- [`2026-08-31-m01-mixed-outcome.md`](2026-08-31-m01-mixed-outcome.md) — M-01 Task 4
  fixed-SHA before/after and 20-process offline evidence; final candidate `5efe3d1` has
  independent-review P0=0/P1=0, but Task 5's one full-pytest attempt on each supported
  Python was terminated by host `ENOSPC`, so dual-Python closure remained open at that
  observation.
- [`2026-08-31-m01-task5-recovery.md`](2026-08-31-m01-task5-recovery.md) — superseding
  M-01 / `G-MEASURE-001` / `G-CODE-001` PASS at final candidate `5efe3d1`, binding fresh
  exact-SHA Python 3.11/3.12 recovery evidence while preserving the earlier `ENOSPC`
  attempts as immutable failed-environment history.
- [`phase-3.md`](phase-3.md) — historical planted-fixture GitHub Action integration smoke.
  It predates the complete evidence-bundle and workflow-exit requirements.
- [2026-12-27 client replay](2026-12-27-client-replay.md) — local R-01 development replay with
  unchanged certification rules and matched whitespace controls. G-RECALL-002 remains open.
- [2026-12-28 forward audit](2026-12-28-forward-audit.md) — 0 receipts on 11 real historical
  changes. No precision estimate. The 33/40 development result did not transfer.
- [2026-12-28 single-pass inputs](2026-12-28-iterable-examples.md) — two private signals and
  one verified offline receipt on known regressions. Default behavior unchanged.
- [2026-12-28 old test clients](2026-12-28-usage-traces.md) — input supply improved on
  historical changes. No additional verified defect on the development sample.
- [2026-12-28 Python PR inventory](2026-12-28-pr-inventory.md) — metadata overlap only.
  No qualification or product measurements.
- [2026-12-28 maintenance windows](2026-12-28-forward-window.md) — 12 stable historical
  boundaries, including 9 outside the earlier heads. No severity labels or recall estimate.
- [2026-12-28 optional test dependencies](2026-12-28-runtime-extra.md) — startup verification
  on four previously failing base environments. No historical review retried.
- [2026-12-28 committed client pairs](2026-12-28-client-pairs.md) — two new comparisons
  on 156 changes without a new receipt. Available in the private opt-in mode.
- [2026-12-28 callback consumption](2026-12-28-callback-visits.md) — one offline receipt
  on a known regression, with three later repair replays. No promotion.

## Required report structure

Every new report includes:

1. status (`PASS`, `FAIL`, `INSUFFICIENT`, or `INVALIDATED`) and exact Gate IDs;
2. code SHA/dirty state, policy/config, lock/interpreter/OS/executor digests;
3. provider/model/prompt/schema/tool versions and pricing snapshot when applicable;
4. preregistration/protocol/manifest and their digests;
5. population, unit, strata, inclusion/exclusion, n, cluster count, retries, stops, budget;
6. criteria-versus-result matrix;
7. raw numerator/denominator/point/interval and DEFER/missingness taxonomy;
8. finding-, PR-, opportunity-, cost-, latency-, and security-level results as applicable;
9. complete content-addressed artifact inventory and offline verification command;
10. every failed/retried/excluded arm, protocol deviation, and ambiguous cost;
11. permitted claims and explicit non-claims;
12. independent protocol/result reviewer findings and resolutions.

## Evidence rules

- Machine-readable `report.json` is authoritative over rounded prose.
- The artifact manifest is written last and is immutable after sealing.
- Corrections append an erratum or superseding report; they do not erase the original.
- Private source/hidden truth may remain access-controlled, but the committed/public manifest
  carries safe metadata and digests sufficient to identify missing evidence.
- A private URL alone is not a reproducible evidence bundle.
- A second run on the same planted fixture is a repeated integration smoke, not independent
  statistical replication.
- Failure to meet minimum n/events is `INSUFFICIENT`, not a pass or a discretionary extension.

Use the minimum bundle schema in `evolution-gates.md` as the starting directory layout.
- [固定策略的 220 次回放与修复验证](2026-12-28-joint-policy.md) · D-294 · 仅开发集。
- [未能生成调用的 186 次改动](2026-12-28-usage-gap.md) · D-295 · 静态诊断。
- [嵌套调用和文档示例的增量回放](2026-12-28-client-slices.md) · D-296 · 离线开发验证。
- [新来源的 299 次改动和 108 次复验](2026-12-28-independent-history.md) · D-297 · 只做数据准备。
- [参数变动和旧调用失效](2026-12-28-api-drift.md) · D-298 · 未标注凭证保留待审。
- [2,271 次对照候选的历史核查](2026-12-28-natural-source-controls.md) · D-301 · 仍需独立判定。
- [旧版位置调用与关键字调用对比](2026-12-28-position-pairs.md) · D-300 · 私有检查。
- [501 次旧记录中重新定位的 7 个引入点](2026-12-28-history-recovery.md) · D-302 · 开发用历史数据。
- [冻结策略在恢复案例上的 7 次漏测](2026-12-28-recovered-transfer.md) · D-304 · 开发集。
- [空序列边界探测与 Click 的一次弃权](2026-12-28-sequence-boundaries.md) · D-306 · 开发诊断。
- [225 次开发改动的完整私有成对检查](2026-12-28-private-portfolio.md) · D-308 · 11 次可比较。
- [浅副本的共同祖先和完整补丁](2026-12-28-shallow-inputs.md) · D-309 · 仅修复输入准备。
- [2,090 次独立候选修复与 600 次复验](2026-12-28-history-extension.md) · D-299 · 仅样本准备。
- [版本去重和 8 组同项目配对](2026-12-28-history-pairing.md) · D-305 · 均待独立评审。
- [私有回调检查的接入和普通环境结果](2026-12-28-callback-pairs.md) · D-307 · 工程验证。
- [对象深复制遗漏显式设置](2026-12-28-copy-state.md) · D-310 · 已知问题的开发复现。
- [同一离线策略的 98 次调用与签章复核](2026-12-28-development-policy.md) · D-311 · 仅开发数据。
- [深复制检查进入私有成对审查](2026-12-28-state-pairs.md) · D-312 · 全库 2,971 项通过。
- [69 个新项目的 801 个候选修复](2026-12-28-maintenance-window.md) · D-313 · 仅样本准备。
- [403 个版本互不重叠的对照候选](2026-12-28-maintenance-controls.md) · D-315 · 仅样本准备。
- [生成器的 15 次前缀回放](2026-12-28-generator-consumption.md) · D-317 · 9 次可比较。
- [对 15 次调用重新观察类型与文本](2026-12-28-generator-values.md) · D-318 · 开发诊断。
- [801 个候选修复的四版本复验](2026-12-28-maintenance-repeats.md) · D-314 · 25 组可复现。
- [新增 9 组独立评审候选](2026-12-28-maintenance-pairing.md) · D-316 · 累计 17 组。
- [两套整份改动盲评草稿](2026-12-28-whole-change-packets.md) · D-320 · 本地核验，尚未分发。
- [生成器检查覆盖 2,012 个开发改动](2026-12-28-lazy-expansion.md) · D-321 · 13 个可比较。
- [当前私有策略完整重跑 225 个改动](2026-12-28-current-relations.md) · D-322 · 15 个可比较，4 个分歧。
- [在成对检查中实际读取生成器](2026-12-28-generator-pairs.md) · D-319 · 三次有效比较，未出现新分歧。
- [`attest investigate` 与 v0.3.0 在 17 个真实上游改动上的对比](2026-12-28-investigation-upstream-changes.md) · D-340 · 重大缺陷 4/7 对 0/7，目标未达到。
- [`attest investigate` 与 v0.3.0 在 14 个新改动上的对比](2026-12-29-investigation-new-changes.md) · D-345 · 重大缺陷 3/5 对 0/5，目标未达到。
- [`attest investigate` 在第三批 16 个新改动上的结果](2026-12-30-investigation-third-batch.md) · D-354 · 重大缺陷 5/7，45 条告警中 43 条属实，目标未达到。
- [`attest investigate` 在第四批 32 个新改动上的结果](2026-12-31-investigation-fourth-batch.md) · D-356 · 重大缺陷 15/15，135 条告警中 127 条属实，精确率目标未达到。
