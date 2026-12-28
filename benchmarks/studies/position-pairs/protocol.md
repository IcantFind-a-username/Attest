# R-01 positional binding comparisons

D-300, private opt-in extension of D-292. Baseline feature/client-probe-replay
5ecbdb7 plus D-298 local checkpoint 4757405a949ab87ca9fcaf858061b5cdbed15df3bfa64bd7d326c246f1ac75d0.
Independent from E-02. D-298 exposed an ambiguous compatibility break, not
a validated detection. Never publish or certify a shadow result. Keep every
binding, intent, budget, containment, model and author-facing default unchanged.

Bounded literal calls in committed base tests only. Try the original positional
call and the same data named according to its old parameters. Require at least
one parameter to have moved to another slot. Both invocations must bind both
signatures, with no missing or ambiguous input. Do not evaluate the test body
or copy expected values. Materialize a single directly observed list or tuple
wrapper where present. Preserve previous ordering, two total pairs at most,
no argument text in records, unchanged private 12-run agreement check.

Files src/attest/review/{position_pairs,relation_shadow}.py, cli/main.py, tests,
docs, measurement script. No external writes, spending, default or release changes.
Run the same D-298 sample, keeping scope and quarantine, and 76 historical Attest
self-merges. Check new eligibility behind prior pairs. Freeze before execution.
Run only the new pairs in isolation. Missing inputs, lost or inconclusive
agreement kept separately. Never pool across studies or claim product scores.

Frozen plan SHA-256 447a7ab984165544560b8b853ed66c52b1b1a83c608c04a4cc535b6bf66549ad.
2012 rows including 76 self-merges, one new eligible comparison.
