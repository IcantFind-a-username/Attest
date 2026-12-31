# Contributing to attest

This page is for someone changing attest, not someone using it. If you are installing it, the
[README](../README.md) is the whole of what you need and this page is not.

**Start with [`AGENTS.md`](../AGENTS.md).** It is the standing construction guide and it binds
coding agents and people equally: instruction authority, the product invariants, git discipline,
the spend rules, and the stop-and-ask conditions. The complete documentation map is
[`docs/README.md`](README.md).

| what you want | where it is |
|---|---|
| why something is the way it is | [`DECISIONS.md`](../DECISIONS.md) — every material trade-off, dated, with its reversal condition |
| what has been measured, and when | [`docs/acceptance/`](acceptance/) — dated reports; append-only evidence, never current plans |
| the gates a change has to pass | [`docs/acceptance/evolution-gates.md`](acceptance/evolution-gates.md) |
| the order the remaining work is done in | [`docs/mainline.md`](mainline.md), then [`docs/roadmap.md`](roadmap.md) |
| what every API dollar was spent on | [`DEVSPEND.md`](../DEVSPEND.md) — the sole owner of the cap, the settled total and the remaining headroom |
| the drawer of findings that did not earn a fix | [`docs/backlog.md`](backlog.md) |
| the target contracts | [`docs/architecture/target-algorithm.md`](architecture/target-algorithm.md) |

## The rules that are not obvious

- **`DEVSPEND.md` is authority, not a log.** Read it before any paid work. Its
  `Total API spend: $X of $Y.` line is the only machine-readable one and every paid preflight
  parses it; it is updated at the end of every window.
- **A measurement is named at its actual evidence level**, with numerator, denominator, interval,
  abstention and version. A silence is an abstention and never a true negative.
- **Never weaken a regression pin, skip or xfail a failing security test, lower the kernel
  coverage floor, change a denominator, or relax a receipt check to make the suite pass.**
- **One RED test per behaviour change**, observed failing before the implementation. Orders that
  only diagnose or measure carry no RED — their deliverable is the number.
- **Historical acceptance reports are append-only.** A correction is a visible erratum, never a
  rewrite that erases the original observation.

## Local development usage

The current CLI remains available while the receipt-only architecture is implemented:

```text
attest review [--base REF] [--alpha X] [--budget USD] [--k N]
attest verify <finding-id> --reproduced|--not-reproduced
attest feedback <finding-id> --fix|--good|--dismiss
attest stats [--since 7d|2026-09-01] [--drawer] [--json]
```

`attest verify --reproduced` currently updates local legacy gate bookkeeping. Do not treat
it as a trusted differential receipt or include it in autonomous-certification metrics.

BYOK model credentials are resolved through the provider SDK's standard credential chain.
Never expose them to generated tests or project code. Per-repository configuration currently
lives in `.attest.toml`; the evolution roadmap moves safety policy to a trusted base-owned
source. The local ledger under `.attest/` is gitignored.

## GitHub Action

The repository includes a self-installing composite Action and an
[example workflow](../examples/pull-request.yml). Read the
[current safety guide](github-action.md) before using it.

The Action is not yet approved for untrusted production deployment. Forks are skipped, and
same-repository head code still runs in a best-effort same-runner boundary. The roadmap
requires a privileged-controller/secretless-executor split and OS-level isolation before an
external pilot.

The historical 60-second acceptance criterion covered the initial status comment from job
start, not completion of differential verification; the current verification deadline can
be longer. No final-review-under-60-seconds claim is made.

## Check pairs of inputs without a model

Use the experimental relation check on a **committed Python change**. It needs Git
history back to the merge base and a working Docker installation. The first image
build may download project dependencies. Run this on a local repository you trust.

```bash
attest review --base HEAD^ --relations only
attest review --base origin/main --relations only --json
```

For a self-contained demonstration, run `python scripts/probe/relations_demo.py`
from this checkout after installing the package. The script makes two temporary
commits and removes its repository and ledger on exit. Pass `--json` to save a copy
of the record. In this example a formatting fix breaks a previously successful
floating-point call. A successful run includes this line.

```text
offsets.py:6  zone(1) vs zone(1.0)  lost_agreement (base: same repr, head: value vs ValueError)  (12 runs)
```

- `only` skips the model and writes a private `relation_shadow` row to
  `.attest/ledger.jsonl`. It has no API cost. `shadow` runs a normal review, with
  its usual model costs, then uses the remaining verification time for the same check.
  It can run even when discovery proposes nothing. There is no new CI or config default.
- The check compares the merge base with the HEAD resolved at entry. Uncommitted
  edits are ignored. It reads up to 40 existing Python files with additions in
  path order, skips sources over 400,000 bytes and tries at most two pairs.
  Existing one-argument, repetition and docstring pairs keep priority.
  The default verification budget is 600 seconds.
  Each pair costs up to twelve isolated calls. There is no automatic host fallback.
- The check targets existing public top-level functions. Compatible annotations
  suggest a pair such as `1` and `1.0`. A direct operation on the old parameter,
  such as `s.strip()`, can suggest a pair even without annotations.
- For multi-argument functions, a single-line example in the old docstring can
  supply arguments. Given `>>> cost(3, [2, 4], scale=2)`, the second call passes
  `iter([2, 4])` with the same other inputs. Both signatures must bind the call.
  Only small literal sequences and bounded integer ranges are transformed.
  Examples with arbitrary expressions or directives are skipped. The planner
  never executes the docstring or uses its stated answer.
- A second rule recognizes functions that materialize variadic inputs before
  repeating the resulting pools. Two singleton pools allow comparison with a
  single-pass input, even when the function chooses an element at random.
  A new requirement to read the same iterator twice can then become visible.
- If a slot remains, the planner also looks for direct calls to an edited
  function in the merge base's `test_*.py` and `*_test.py` files. For example,
  `cost(3, [2, 4], scale=2)` can supply both the list and a one-pass variant.
  The planner can resolve simple imports and literal parameter rows. It reads
  syntax only and discards assertion answers. The scan has a 4 MB source budget
  and considers up to six candidate calls. A test added on the head cannot
  supply an argument. Check `client_clipped` and `client_unreadable` for limits
  on this optional scan.
- If an argument changes position and a slot is still free, a second scan
  of up to 4 MB looks for a literal positional call in the old tests.
  For example, when a parameter is inserted before `suffix`, the old
  `render("a", "!")` can be compared to `render(value="a", suffix="!")`.
  Both must bind to both signatures. A direct `list` or `tuple` around the
  test call is retained to observe the returned items. Variadic signatures
  and dynamic arguments are excluded. The two scans share the same pair
  limit, clipping flag and unreadable count.
- Both inputs must return the same normalized Python `repr` on the base. Each
  input must produce the same observation three times per revision. At least one
  input whose outcome changes must execute an edited line on every head repeat
  for `lost_agreement`. A common output shift can preserve `agreement`.
- `lost_agreement` is a reason to inspect a contract. Output formatting can change
  deliberately, and `repr` may obscure or exaggerate differences. The ledger keeps
  digests and coarse outcomes, omitting raw return values and exception messages.
  For docstring and test pairs it also omits the original arguments. The CLI
  prints the function name and comparison. JSON carries `calls=[]` with
  `basis=base_example` for docstrings, `basis=base_client` for test sequence
  pairs and `basis=base_position` for positional comparisons.
  It has no authority to certify, rank, label, price or publish a finding.
- Check `reason`, `deferred`, `skipped_files` and `unattempted` before interpreting
  an empty result. `no_base_agreement` means the old calls did not establish the
  relationship. `missed_change` means the trace did not establish coverage of the edit.
  `unsupported_tree` covers tracked symlinks or submodules. A missing backend or
  exhausted deadline leaves the comparison unresolved. Exit code zero is not a
  clean bill of health.

## Review a commit with agents logged in on this machine

`attest investigate` lets command-line agents search a committed change. It uses the operator's own login, so it needs no API
key and has no entry in the spend ledger. It needs Linux with `bwrap`; Docker is not used.

On macOS, run it and its tests in a virtual machine with Ubuntu 24.04, with the clone on the machine's own disk; natively it refuses, because
nothing else there isolates the project's code. Ubuntu 24.04 forbids `bwrap` its namespaces until a profile allows them. Install
`bubblewrap`, write this to `/etc/apparmor.d/bwrap`, and run `sudo apparmor_parser -r /etc/apparmor.d/bwrap`:

```text
abi <abi/4.0>,
include <tunables/global>
profile bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,
}
```

`bwrap --unshare-all --ro-bind / / true` then ends without a message. So far this was done on x86-64 only, never on an ARM processor.

```bash
.venv/bin/attest --repo /path/to/project investigate --base main
```

It works on changes in any language. `src/attest/data/toolchains.toml` says per language which project files name a project, how its
dependencies are fetched and built, and which program runs a script. A language without a row there is driven from a shell script
with the programs of the machine. Code of the change never runs with a network. Where a package manager runs the project's own files
(Bundler, Gradle, Maven, MSBuild, CMake), it fetches for the base tree, and head uses what lies there: a dependency that the change
adds is missing then, and the failed build is named. `--setup COMMAND` prepares both trees when the usual installation is not
enough; it has a network and sees no secret. A program that is missing and a preparation that fails are named, and the review is unfinished.

Every project that the changed files belong to is prepared, whatever their languages. When only a layer in C or Rust changes, the
Python, Ruby, Node, PHP, Elixir or Perl project around it is prepared as well, for its users see the change there. Of a large build
only the changed modules are made (Maven, Gradle, Cargo), and head starts from what the build left on base where the tool allows it.
Preparing takes minutes in some projects; the finders read meanwhile, and their time limit does not count what they had to wait.

What was fetched and built for base stays in `.attest/environments/kept/` of the reviewed project, and the next review goes on from
it. Nothing of head is written there. It can take gigabytes, is made anew after 30 days or when an installed program changes, and
can be deleted at any time. A second review of the same project at the same time starts from scratch. When a step is cut off at its
time limit, the rest of that project's steps are left out, and the review names the step.

A Python project's dependencies come from `--python`, else from the project's `.venv`, else Attest installs them with `uv`. It keeps
network and foreign code apart: build tools and dependencies are fetched as ready-made wheels, and the project's own build runs
without network. A package without a wheel is left out and named. When compiled sources changed, the build runs for both sides, and
each side uses its own modules. If a build fails, the review says so and is `INCOMPLETE`. System libraries that a package needs must be on the machine.

A change of more than 600 changed lines of code is shared out: files that lie together stay together, about 400 lines to a part, and
one session reads each part. One more session follows what crosses the parts. Up to four work at the same time.

1. A finder reads the diff and both trees and hands in findings, each with a standalone script. A finding is a regression, or
   new behavior that does not do what the project promises. It names its cause and what it rests on: a sentence of the project,
   a plain breakdown (a crash, a hang, lost data), or only the fact that something behaves differently now.
2. Attest replays every script three times on base and three times on head, without network or secrets. Head must fail
   every time. Base must pass every time (a regression) or fail every time in a different way (new behavior). One
   replay may take ten minutes. A script that takes longer is named as a gap.
3. Attest looks up the sentence in the file that the finding names. If it is not there, the finding rests on nothing but the
   difference.
4. Findings with one cause become one entry. All its members are listed, and there is no limit on the number of entries.

No model takes part in steps 2 to 4. The output has three parts:

- **BUGS**: when it breaks, how it breaks, the sentence that promises otherwise, and the command that reproduces it.
- **YOUR DECISION**: behavior that changed while nothing says whether that is wanted. `attest investigate --intended N` answers
  question N of the last review with yes. The answer is kept in `.attest/intended.json`, and the question is not asked again as
  long as the line that it is about reads the same.
- **SMALLER**: one line for each finding that ordinary supported use does not meet, with the name of its script.

Everything stays in `.attest/investigations/<task>/` of the reviewed project.

The same command goes on with a review that was stopped, for example by Ctrl-C or a restart: sessions and replays that had ended
are used as they are, whatever they said. A finished review is not reused, and other agents, prompts or commits start a new one.

A finder that crashes or runs out of time makes the review unfinished (exit code 3), and the output says so; it never counts as
silence. `--finder AGENT[:MODEL[:EFFORT]]` can be repeated: more finders search side by side, and one takes over when the service
of another ends its session. Agents and default models are in `src/attest/data/agents.toml`. When an agent's login would end
during a session, the review waits until it can be renewed and says so. An agent sees the system libraries, its program, its
login file, the change and its own folder. Its shell commands have no network, and project code runs only in Attest's sandbox.

There is no receipt, and nothing is posted to a pull request. On 72 upstream changes that were also used for development, the
stored findings of one finder give 196 entries when they are put together by place: 153 right, 2 wrong, 3 undecided, 38 not
checked. They hit 29 of 33 known major defects. The instructions of the finder, the grouping by cause and the two parts are newer
and not measured. The [record](acceptance/2026-12-31-investigation-fourth-batch.md) on unused changes is about the earlier
version with two finders and two judges.

## Development

Python 3.11 or newer is required. A typical local setup is:

```bash
python -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m pytest
.venv/bin/python -m ruff check .
.venv/bin/python -m mypy src/attest
```

On Windows, use `.venv\Scripts\python` in place of `.venv/bin/python`. The supported
Gate toolchain is pinned in `requirements-toolchain.lock`; use the current branch's lock
and record exact interpreter/tool versions with every Gate result.

Coding agents start with [AGENTS.md](../AGENTS.md). The complete documentation map is
[docs/README.md](README.md). Design decisions are preserved in
[DECISIONS.md](../DECISIONS.md); dated reports remain evidence rather than current plans.

