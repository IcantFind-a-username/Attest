# R-01 opt-in old test clients

Baseline 5ecbdb7 plus D-291. Use all 156 D-288 development changes, in the same
order. Append the 76 historical Attest PRs from D-287 for static compatibility
checking only. No inputs from the D-289 or D-290 reservations. Take up to two
pairs per change. Retain the previous priorities and all original pairs. Only
when there is room, attempt direct public calls with one bounded nonempty sequence
from a committed base test, binding both signatures. No expected answers.
Freeze call bytes before execution. No retry or selection on outcomes.

Plan SHA-256 `e73280d5310f77d49de77b32a148c814a7b53c9931fa9984c2e923d93ecd9a2f`.
Use the guarded private comparator on each new pair in the first 156 records.
Independently replay the new iterator variant through the D-285 container driver
and sealed v6.1 check. No private signal can establish detection or enable
publication. No inference from an unattempted pair. Retain unavailable trees,
omitted calls, status and whether each pair was scheduled or only planned.
