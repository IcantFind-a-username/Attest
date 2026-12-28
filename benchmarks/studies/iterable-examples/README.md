# Single-pass input study

The [protocol](protocol.md) covers the previously known cases. The [addendum](addendum.md)
defines the secondary unlabelled scan. The private relation check never invokes the certifier.
A separate offline experiment replays the iterator variant for **every** scheduled new pair
regardless of the shadow verdict. Both the hypotheses and the variant are fixed before running.
The repair check uses the resulting tests verbatim with future commits for scoring only.

## Verify local records

In a checkout with the local `.attest/corpora/real-forward-20261227` directory from this run,
use these commands from the project root. No model, network or Docker daemon is needed. Attest
checks the sealed receipt against the local controller key. Keep that key private.

```sh
e=docs/acceptance/evidence/2026-12-28-iterable-examples
primary=8afc3c3b1e60af584a3c7b15ae65e6816bf1075375ba472292bc0bc84d073fc1
secondary=42c1bc19d91d0dc0ec4f87043f142d634278c413b0bbfcd92fcc9334857a44b3
.venv/bin/python scripts/corpus/example_audit.py audit --digest "$primary" | cmp - "$e/report.json"
.venv/bin/python scripts/corpus/example_audit.py audit --secondary --digest "$secondary" | cmp - "$e/secondary.json"
.venv/bin/python scripts/corpus/example_repairs.py --digest "$primary" | cmp - "$e/repairs.json"
```

## Rebuild in a clean checkout

Use the project toolchain, Docker and the disposable historical repositories from the
[forward audit](../forward-audit/README.md). Only the original source trees and the
`forward_oracles.py project` reference data are needed. Do not run tests from a historical
repository directly on the host. Use a new private output directory for each reproduction.

For the primary sample run `example_audit.py freeze` and pass its printed plan digest to
`example_audit.py run --digest DIGEST`. After auditing, run
`example_repairs.py --digest DIGEST --execute` once to generate the repair checks.
These are internal study scripts in `scripts/corpus/`, invoked with the project interpreter.

For the secondary sample, stage read-only public commit snapshots in fresh disposable clones.
The full set of requested heads per library is fetched together to retain the first parent of
each commit. This screen uses neither the original resolution reason nor a test outcome.

```sh
PYTHONPATH="$PWD/scripts/corpus" .venv/bin/python - <<'PY'
import json
import subprocess
from example_audit import CORPUS, INPUTS, REPOSITORIES, population

prior = {e.head for e in population()}
refs = json.loads((INPUTS / "2026-09-05-forward-pairs.json").read_text())["pairs"]
for lib, origin in sorted(REPOSITORIES.items()):
    heads = sorted({r["fix"] for r in refs if r["repo"] == lib
                    and not r["resolved"] and r["fix"] not in prior})
    repo = CORPUS / "other" / lib / "repo"
    repo.mkdir(parents=True, exist_ok=False)
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "fetch", "--no-tags", "--depth=3",
                    "https://github.com/" + origin + ".git", *heads], check=True)
    subprocess.run([*git, "checkout", "--detach", heads[0] + "^"], check=True)
PY
.venv/bin/python scripts/corpus/example_audit.py freeze --secondary --prepare-scan
```

Pass the secondary digest to `example_audit.py run --secondary --digest DIGEST`. Use the
same digest for the corresponding audit. Reproduction can vary with the interpreter, Git,
image, and dependencies. Keep all deferred calls. A run on known data cannot establish
generalization, production precision or a guarantee of no false positives.
