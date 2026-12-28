# R-01 verification from base clients

Local development experiment. See the [protocol](protocol.md) and
[results](../../../docs/acceptance/2026-12-28-usage-traces.md). Retain D-287 iterator
variants as the first probes, then rotate across direct test clients in the old tree.
Use one order over anchors and client kinds, independent of outcomes. Limit each
edge to six probes in total. Bounded literals, explicit imports, local straight-line
bindings, literal parameter rows, simple inheritance and direct package exports
are discovery hints. No claim that they establish a contract.

To reproduce, use an unused local workspace with the D-286 and D-287 repositories
and the full secondary scan files, the locked environment, Linux container images
and no credentials in the executor. The plan contains private call expressions.
Keep it outside version control. From the Git root run these commands.

```sh
python scripts/corpus/usage_audit.py freeze
digest=e767a632c639ab579fead804d59cb9059107025e2c4ebc348284e7f5f47fd252
python scripts/corpus/usage_audit.py run --digest "$digest"
python scripts/corpus/usage_audit.py audit --digest "$digest"
```

Only run the last command on the original files to verify the results in place.
The private bundles and controller keys stay local. The audit checks the full plan,
the exact set of trials, absence of extra bundles, replay test bytes and seals.
It does not award semantic credit. Time and newly sealed identifiers can vary.
A refused archive is recorded and never retried through a weaker extractor.
