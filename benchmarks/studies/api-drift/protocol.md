# R-01 public call compatibility pilot

D-298 development only, starting at 5ecbdb7 plus D-296 checkpoint. Independent of
E-02 source qualification. Use the same 92 old D-286 changes and 1844 old D-287
scan entries, preserving their known exposure. Quarantine an overlapping secondary
introduction reserved by D-290 before any code access. No use of the independent
history, PR, SWE-bench or BugsInPy holdouts. Restrict to ordinary Python behavior.
No product, policy, publication or isolation change, no model, no kernel changes.

Measure pre-existing public function signatures with removed keyword names,
changed positional order, new required arguments and changed default values.
Only top-level synchronous public functions present in both revisions, without
decorators. Use closed old calls from the function's own documentation and old
tests. Allow a one-variable predicate consisting only of simple literal comparisons.
Never import anything on the host. Include a positional-to-keyword variation only
if valid under the old signature. Demand a concrete binding difference or omitted
changed default before proposing a call. No newly supplied values or new tests
from the reviewed revision. No fix identities or product outcome selection.
Keep all cases including empty, unsupported, missing runtime and refused cases.

At most two calls per change, lexical rotation across changed functions, original
spelling before generated variation. Unavailable or out-of-scope changes remain in
the inventory. Register the entire plan and runtimes before evaluation. Route
through the D-294 unchanged v6.1 offline path, three recordings plus three repeats,
no retry. No use of signature changes alone as proof. Verify each sealed receipt
and check the meaning separately before any credit. Only unlabelled opportunities
on secondary changes, no scored negatives, no claim about recall or precision.

Frozen plan SHA-256 9ef980222152e581b09aac2f877572683f9671522fc60ca846de0df1167011a0.
21 calls on 13 historical changes in 1936 registered rows.
