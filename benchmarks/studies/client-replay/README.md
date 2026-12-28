# Local client replay

A client is a short piece of Python that uses the result of a library call. For example, a
cache insertion is followed by a lookup, and a streaming API is asked for only its first
batch. A real consumer sometimes fails where observing the representation of the intermediate
object only shows that two versions differ.

This instrument runs outside the review and publication flows. It leaves the normal review
defaults, pricing and certification code alone. The fixed study uses **development data**.
The [dated report](../../../docs/acceptance/2026-12-27-client-replay.md) describes the source
of the proposals and the limits of the number.

## Check another local Python change

From the Attest checkout with its dependencies installed and a working Docker daemon, run

```sh
.venv/bin/python scripts/corpus/client_replay.py --repo /path/to/checkout \
  --base HEAD^ --clients /path/to/clients.jsonl --run-id example-1
```

The local mode compares committed HEAD against the resolved merge base. It supports a single
hunk in one existing Python file. It reads the base tree's test contracts. With no
`--clients`, those contracts supply all the calls. With a portfolio they supplement the supplied
examples. Local mode never loads the forty, the study's clients or any archived probes.

Use one JSON object per line. For a function in `src/shop.py` a row can look like this.

```json
{"path":"src/shop.py","symbol":"cart","purpose":"Get the first item's price.","environment":"default","call":{"imports":"import shop","setup":"items = [('cup', 7)]","expression":"shop.cart(items)[0].price"}}
```

Use the exact repository-relative path and a touched definition name. An empty symbol selects
a module-level change. Document the consumer's purpose and make the call meaningful for a
real client. Keep examples independently motivated by a public API, an existing caller or a
test. Do not add an assertion, supply the expected outcome, replace the implementation, or
turn an arbitrary value difference into an exception. Keep the portfolio outside the reviewed
head's control. These are executable programs. They pass through the existing probe parser
and run only in the Linux container. The base revision records the expectation.

The runner deduplicates by environment and complete call, freezes all calls in
`.attest/corpora/client-replay/<run-id>/plan.jsonl`, refuses a portfolio over 24 calls per hunk
and refuses to overwrite an existing run. Each trial goes into a per-repository
`trials.jsonl`. An accepted row gives the bundle path relative to the run directory.
Only a verified, task-bound receipt is counted. A run with no applicable call abstains.
Keep the controller keys local. None of this publishes a comment.

## Reproduce the forty

The study uses the existing `mutations-v1-recall` scratch corpus. Keep the eight prepared
clones at the original `tip` revisions in `.attest/corpora/mutations-v1-recall/<library>/repo`.
On a fresh machine, populate **new, disposable** clones with the snapshots named in
[`sample.jsonl`](../mutations-v1-recall/sample.jsonl), then run
`.venv/bin/python scripts/corpus/mutation_recall.py build` once. The original builder checks
out revisions and creates commits in those clones. Use no working repositories for that step.

Build the second environment, then run both panels with unused identifiers. Standard calls
use the regular manifest-built production images. The two calls requesting `musl` use a
Python 3.13 Alpine image without a glibc shim.

```sh
docker build -t attest-observe-musl:1 benchmarks/studies/client-replay
.venv/bin/python scripts/corpus/client_replay.py --run-id fixed-v2 --workers 6
.venv/bin/python scripts/corpus/client_controls.py --run-id spacing-v2 --workers 4
.venv/bin/python scripts/corpus/client_score.py --run-id fixed-v2 --controls spacing-v2
```

To verify the original local result without starting containers or making model calls, run

```sh
.venv/bin/python scripts/corpus/client_score.py --run-id fixed-v1 --controls spacing-v1
```

The local Git objects, trial records, bundles and sealing keys are required. Preserve these
before pruning any disposable clones. Freshly built commits and container images can have
different digests. The scorer checks the complete source edit against the frozen sample,
the exact caller, all trials and the seals in the named run. A new run on the same data is
a reproducibility check. For a future estimate of detection, freeze a generation policy and
budget before anyone who designs the clients sees the evaluation repositories or labels.
