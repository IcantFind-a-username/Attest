# Paired inputs on committed Python changes

This is a local R-01 diagnostic for D-284, dated 2026-12-27. It uses
`attest.relation-shadow.v1` on top of `6ddc3a72785d53da2695ccfe256a94ea9b8164f8`.
The question was whether the diff supplies any executable comparisons without
waiting for a model finding. No bug labels, public claims or API purchases were made.

## One constructed change

`python scripts/probe/relations_demo.py --json` creates a small timezone-formatting
example in a temporary Git repository. This is a reduced example, with no upstream
checkout. On the base, both calls return a timezone whose name contains unexpanded
format placeholders. A change to integer format fields makes `zone(1)` return a
timezone and `zone(1.0)` raise `ValueError`. The check reports `lost_agreement`.
Both calls reached the edit in all three head runs. Twelve isolated calls completed
on the packaged build. A separate CLI run on the same change with an empty mock
proposal kept the regular review silent and recorded the difference privately.
These are two paths through one fixture.

## Supply per pull request

The source is Attest's own history at `6094a2cfba028299a86b550281b5b669ec05c63e`.
Take every first-parent two-parent merge with a subject starting with
`Merge pull request #` and a PR number, newest first. Compare each merge with
its first parent. Keep docs-only changes in the denominator. Count a PR with
multiple pairs once. The first 50 merges informed development of the second
rule. The remaining 26 earlier merges were set aside until that rule was fixed.
The table shows 95% Wilson intervals for the fraction with at least one pair.
They are descriptive. A single repository's successive changes can be dependent.

| Rule and sample | PRs | With additions to existing .py files | PRs with pairs | Pairs | Interval |
|---|---:|---:|---:|---:|---:|
| Initial annotations, newest 50 | 50 | 32 | 0 | 0 | 0–7.1% |
| Annotations and base operations, same 50 | 50 | 32 | 3 | 3 | 2.1–16.2% |
| Combined rule, earlier 26 | 26 | 16 | 2 | 3 | 2.1–24.1% |
| Combined rule, all | 76 | 48 | 5 | 6 | 2.8–14.5% |

Four of 344 candidate file entries exceeded the scan cap. All six suggestions
came from old string operations. No supported pair was available on 71 PRs.

## Pilot execution

The five eligible merges were run once each with Docker, a 600-second verification
budget per PR, at most two pairs per PR and three fresh runs per input and revision.
The pilot predates the recorder import alias and rejection of empty representations.
All 76 static plans were checked against the final implementation. Pilot call and test
digests were checked separately. No pilot outcome triggered a different input or retry.

| PR | Function | Old operation | Calls | Observation |
|---|---|---|---:|---|
| 53 | `parse_probe` | `strip` | 6 | `no_base_agreement` |
| 42 | `check` | `strip` | 12 | `missed_change` |
| 37 | `categorise_failure` | `lower` | 12 | `agreement` |
| 14 | `from_reason` | `lower` | 12 | `agreement` |
| 13 | `collapsed` | `strip` | 12 | `agreement` |
| 13 | `from_reason` | `lower` | 12 | `agreement` |

The pilot ran 66 calls. On #53 both old calls raised exceptions. On #42
both head calls missed the edit. Four pairs across three PRs established an
agreement on the base and retained it on the head. This gives a usable
comparison on **3/76 PRs** (3.9%, descriptive 95% Wilson interval 1.4–11.0%).
The other 73 PRs are abstentions. The double observation on #13 still counts
as one PR. No lost agreement was seen in the three measured PRs (0/3,
interval 0–56.1%). No PR was adjudicated for defects. Neither a silence nor a
preserved agreement establishes the absence of a defect. Recall and precision
remain unknown.

The next question is whether the project's own callers can supply valid arguments
that actually reach the edit. Any comparison with that approach should keep a
separate evaluation sample and report the number of PRs reached.

## Reproduce the static counts

Run from this checkout with Attest installed and a full local copy of the
specified history under `.attest/corpora/attest`. No project function is
imported by this planning step.

```python
import re
import subprocess
from pathlib import Path
from attest.review.relation_shadow import _plan

root = Path(".attest/corpora/attest")
tip = "6094a2cfba028299a86b550281b5b669ec05c63e"
log = subprocess.check_output(
    ["git", "-C", str(root), "log", tip, "--first-parent", "--merges", "--format=%H %P %s"],
    text=True,
)
rows = []
for item in log.splitlines():
    head, base, _, subject = item.split(" ", 3)
    pr = re.match(r"Merge pull request #(\d+)", subject)
    if pr:
        pairs, files, skipped = _plan(root, base, head)
        rows.append((int(pr[1]), len(pairs), files, skipped))
assert len(rows) == 76
for sample in (rows[:50], rows[50:]):
    print(len(sample), sum(count > 0 for _, count, _, _ in sample))
    print([(pr, count) for pr, count, _, _ in sample if count])
```

The operational limits and result fields are documented in
[the contributor guide](../contributing.md#check-pairs-of-inputs-without-a-model).
The planner has no budget for finding valid arguments beyond its fixed examples.
Identifier matching cannot resolve all aliases or rebinding. Comparing normalized
representations can miss a behavior change or surface an intentional change. Three
repeats measure consistency in one environment only. This diagnostic supplies no
basis for relaxing the certification or publication rules.
