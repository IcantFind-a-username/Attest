# Upstream regression audit

This local retrospective study checks transfer of the fixed [client replay](../client-replay/README.md)
portfolio. The [protocol](protocol.txt) preceded the plan. [Addenda](addenda.txt) record the
subsequent diagnostics. Only the scoring process uses repair tests. The plan generator reads the
historical study files to extract commit identities. Prior knowledge of these libraries and
reports prevents a blinded performance claim.

## Verify this checkout

From the project root, the following command checks the two pinned plans, all ledgers and the
reference traces in the private study directory. No Docker daemon, model key or network is needed.

```sh
.venv/bin/python scripts/corpus/forward_score.py | cmp - docs/acceptance/evidence/2026-12-28-forward-audit/report.json
```

The score requires the same test on all four revisions and the intersection of matches over the
three project-policy rounds. A warning-only failure remains visible. Every planned trial must
exist exactly once. Accepted receipts would need a valid seal and independent adjudication. The
script cannot award semantic credit from location, or estimate precision from silence.

## Rebuild on a separate checkout

Use the project's locked Python toolchain and a local Docker daemon. Keep scratch directories
under the checkout on a path Docker can mount. Use the [R-01 setup](../client-replay/README.md)
through the build of the forty to recover historical probe locations. No new model calls or
mutation reviews are necessary. The following prepares fresh disposable shallow repositories
from the study's Git object IDs. Fetching is read-only. Never execute upstream tests on the host.

```sh
export PYTHONPATH="$PWD:$PWD/scripts/corpus"
.venv/bin/python - <<'PY'
import subprocess
from forward_replay import CORPUS, cohort
from mutation_recall import REPOSITORIES

edges = [*cohort(), *cohort("survival")]
for name in sorted({p.library for p in edges}):
    repo = CORPUS / name / "repo"
    repo.mkdir(parents=True, exist_ok=False)
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    url = "https://github.com/" + REPOSITORIES[name] + ".git"
    chosen = [p for p in edges if p.library == name]
    subprocess.run([*git, "fetch", "--no-tags", "--depth=2", url,
                    *[p.head for p in chosen]], check=True)
    subprocess.run([*git, "checkout", "--detach", chosen[0].base], check=True)
PY
docker build -t attest-base-observe:1 benchmarks/studies/forward-audit
for sample in transfer survival; do
    .venv/bin/python scripts/corpus/forward_replay.py freeze "$sample" || exit 1
    .venv/bin/python scripts/corpus/forward_replay.py run "$sample" || exit 1
    .venv/bin/python scripts/corpus/forward_replay.py relations "$sample" || exit 1
done
.venv/bin/python scripts/corpus/forward_oracles.py ignore
for round in 1 2 3; do
    .venv/bin/python scripts/corpus/forward_oracles.py project --repeat "$round" || exit 1
done
.venv/bin/python scripts/corpus/forward_score.py
```

The study image is for reference tests only. The product selects its own images. The Dockerfile
includes floating dependencies. Compare image IDs in the local manifest before interpreting a
new run. Production probes and the existing relation shadow have different provenance and cannot
be added together. A rebuild never creates an independent validation set.
