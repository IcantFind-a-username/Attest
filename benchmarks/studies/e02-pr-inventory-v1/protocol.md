# E-02 public Python PR inventory

2026-12-28. Metadata only. The local work order names the public benchmark repositories
[ZZR0/SWRench](https://github.com/ZZR0/SWRench) and
[review-bench/ReviewBench](https://github.com/review-bench/ReviewBench). Read the fixed Git
blobs below from no-checkout, partial clones under `.attest/corpora/metadata-85995`.
No task code, test material, assessment, issue text or PR title goes to the reviewer.
SWRench embeds answers and patches in the same JSON lines as the metadata. The inventory
parses each line in the controller, projects identifiers, discards other fields and
stores no text. ReviewBench has a separate answer directory. Never request its blobs.

| Dataset | Commit | Allowed input |
| --- | --- | --- |
| SWRench | `67ae1d4395ac05f800d62b0e13678eadeb9fa5c7` | `data/swr_datasets_d5c5.jsonl` |
| ReviewBench | `64281f31df0863f584544d481463d9efe14d8dfb` | `corpus/manifest.json` |

Keep every Python PR, count exact identity overlap against both splits of the old
500-case inventory and full revision overlap against the baseline's tracked benchmarks,
scripts and docs. Report duplicate PRs, revision reuse and repository overlap separately.
No existing assignment changes. Reserve the whole inventory from development pending
qualification. This metadata reservation permits no product execution. A repository
or PR with no match is only a candidate. Absence of a match does not prove independence.
No reference labels, negative designations, severity, line matches, scoring or predictions.

SWRench commit lists may include revisions after review feedback. A list is not a
faithful PR snapshot without separate chronology checks. Neither a clean label nor a
comment automatically qualifies a control or a major defect. A public reference
can miss correct findings. Keep independent reviewers, forward direction, complete
truth and independent execution requirements in force. Do not pool this inventory
with historical replays or use its sizes as recall or precision denominators.
