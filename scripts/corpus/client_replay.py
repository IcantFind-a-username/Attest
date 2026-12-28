"""R-01 offline experiment. Freeze a portfolio of ordinary calls before running any.

Input sources are functions of the merge base, a single changed Python hunk and
a bank of prior proposals. No model service, reference answers or test outcomes
are available to plan_calls. The bank was developed on this sample. This is a
replay measurement, not a held-out estimate of autonomous discovery.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from collections.abc import Collection, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from container_pairing import ARMS, _append, _digest, _git, _read_jsonl  # noqa: E402
from mutation_recall import WORK  # noqa: E402
from runtime_contract_shadow import archive  # noqa: E402

from attest.certification.intent import INTENT_POLICY_V61  # noqa: E402
from attest.execution.backends import BackendSelection, select_backend  # noqa: E402
from attest.execution.container_adapter import (  # noqa: E402
    CONTAINER_PROFILE,
    ContainerAdapter,
    ContainerImage,
    image_id,
)
from attest.review.candidates import StoredCandidate  # noqa: E402
from attest.review.certify import (  # noqa: E402
    attempt_certification,
    certification_policy,
    certification_task,
)
from attest.review.contracts import contract_probes  # noqa: E402
from attest.review.diffs import parse_diff, resolve_merge_base  # noqa: E402
from attest.review.executor import (  # noqa: E402
    ExecutorLimits,
    ReproSpec,
    VerificationRun,
    execute_differential,
)
from attest.review.gate import GateResult  # noqa: E402
from attest.review.intent import anchored_symbols  # noqa: E402
from attest.review.probe import (  # noqa: E402
    ProbeRefused,
    ProbeSpec,
    parse_probe,
    reaches_the_tree,
    tree_roots,
)
from attest.review.schema import Finding  # noqa: E402

STUDY = ROOT / "benchmarks/studies/client-replay"
RUNS = ROOT / ".attest/corpora/client-replay"
REPEATS = 3
MAX_CALLS = 24
LIMITS = ExecutorLimits(wall_timeout_s=120)


@dataclass(frozen=True)
class Change:
    path: str
    line: int
    symbols: tuple[str, ...]


@dataclass(frozen=True)
class Proposal:
    path: str
    symbol: str
    source: str
    environment: str
    spec: ProbeSpec


@dataclass(frozen=True)
class Call:
    spec: ProbeSpec
    environment: str
    sources: tuple[str, ...]


def plan_calls(
    change: Change, proposals: Iterable[Proposal], roots: Collection[str]
) -> tuple[Call, ...]:
    """A caller can reuse the same bank on other revisions of these functions.

    Never use a task ID, mutation kind, line number or verdict as a lookup key.
    An empty symbol specifically targets module scope, not every definition.
    """
    unique: dict[tuple[ProbeSpec, str], list[str]] = {}
    for row in proposals:
        if row.path != change.path or row.symbol not in (change.symbols or ("",)):
            continue
        if row.environment not in {"default", "musl"}:
            raise ValueError("unknown container environment")
        raw = asdict(row.spec)
        raw.pop("literals_hint")
        spec = parse_probe(json.dumps(raw))
        if not reaches_the_tree(spec, roots):
            raise ProbeRefused("unrelated call")
        origins = unique.setdefault((spec, row.environment), [])
        if row.source not in origins:
            origins.append(row.source)
    if len(unique) > MAX_CALLS:
        raise ValueError("portfolio exceeds fixed bound")
    return tuple(Call(spec, env, tuple(origins)) for (spec, env), origins in unique.items())


@dataclass(frozen=True)
class Pair:
    library: str
    base: str
    head: str

    @property
    def repo(self) -> Path:
        return WORK / self.library / "repo"

    def diff(self, context: int = 3, repo: Path | None = None) -> str:
        return _git(
            repo or self.repo,
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            f"-U{context}",
            self.base,
            self.head,
        )


def read_pairs() -> dict[str, Pair]:
    pairs = {}
    for file in sorted((WORK / "cases").glob("*/manifest.json")):
        row = json.loads(file.read_text())
        pair = Pair(row["repo"], row["base_sha"], row["head_sha"])
        if not re.fullmatch(r"[a-z0-9-]+", pair.library) or not all(
            re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (pair.base, pair.head)
        ):
            raise ValueError("invalid local repository or revision")
        if (
            pair.repo.resolve() != pair.repo
            or _git(pair.repo, "merge-base", pair.base, pair.head).strip() != pair.base
        ):
            raise ValueError("not a local forward pair")
        pairs[file.parent.name] = pair
    if len(pairs) != 40 or len(set(pairs.values())) != 40:
        raise ValueError("expected all forty distinct pairs")
    return pairs


def locate(pair: Pair, repo: Path | None = None) -> Change:
    """Use Git's coordinates. A deletion is anchored at the next surviving line."""
    repo = repo or pair.repo
    diff = pair.diff(0, repo)
    (path,) = parse_diff(pair.diff(repo=repo)).files
    if not path.endswith(".py") or diff.count("\ndiff --git ") or path.startswith("/"):
        raise ValueError("requires one existing Python file")
    (hunk,) = re.findall(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", diff, re.M)
    start, count = int(hunk[0]), int(hunk[1] or 1)
    before, after = (_git(repo, "show", f"{rev}:{path}") for rev in (pair.base, pair.head))
    line = min(start + (count == 0), len(after.splitlines()))
    changed = range(start, start + count) if count else (max(1, start), line)
    symbols = anchored_symbols(base_source=before, head_source=after, changed_lines=tuple(changed))
    return Change(path, line, tuple(symbols))


def load_clients(clients: Path) -> list[Proposal]:
    proposals = [
        Proposal(r["path"], r["symbol"], "client", r["environment"], ProbeSpec(**r["call"]))
        for r in _read_jsonl(clients)
    ]
    if not proposals:
        raise ValueError("missing client proposals")
    return proposals


def bank(changes: dict[str, Change], clients: Path) -> list[Proposal]:
    """Index raw recorded calls by their original source location, then discard the join.

    The ledger's trial/task join is needed only to recover the touched file and
    symbol. Never filter on a differential, original verdict or observed value.
    """
    proposals = load_clients(clients)
    for arm in "CBA":
        root = ARMS / f"arm-{arm}"
        by_task = {
            t["task_id"]: changes[t["unit_id"]]
            for t in _read_jsonl(root / f"trials-arm-{arm}.jsonl")
        }
        if len(by_task) != len(changes):
            raise ValueError("incomplete historical arm")
        for ledger in sorted(root.glob("*-ledger.jsonl")):
            for row in _read_jsonl(ledger):
                if row.get("kind") == "probe_observation":
                    change = by_task[row["task_id"]]
                    spec = ProbeSpec(row["imports"], row["setup"], row["expression"])
                    symbol = change.symbols[-1] if change.symbols else ""
                    proposals.append(Proposal(change.path, symbol, arm, "default", spec))
    return proposals


def prepare_job(
    key: str, pair: Pair, repo: Path, tree: Path, change: Change, proposals: list[Proposal]
) -> dict:
    search = contract_probes(tree, change.path, change.symbols)
    contracts = [
        Proposal(change.path, change.symbols[-1], f"contract:{p.origin}", "default", p.spec)
        for p in search.probes
    ]
    calls = plan_calls(change, [*proposals, *contracts], tree_roots(tree))
    return {
        "unit": key,
        "pair": asdict(pair),
        "change": asdict(change),
        "diff": _digest(pair.diff(repo=repo)),
        "calls": [asdict(c) for c in calls],
    }


def plan_local(repo: Path, base: str, clients: Path | None) -> dict:
    """An ordinary committed change. Read no corpus, ledger or reference label."""
    head = _git(repo, "rev-parse", "--verify", "HEAD^{commit}").strip()
    target = _git(repo, "rev-parse", "--verify", "--end-of-options", base + "^{commit}").strip()
    origin = resolve_merge_base(repo, target, head)
    if not origin or origin == head:
        raise ValueError("no committed forward change to replay")
    pair = Pair("workspace-" + _digest(str(repo))[:12], origin, head)
    change = locate(pair, repo)
    proposals = load_clients(clients) if clients else []
    with tempfile.TemporaryDirectory() as scratch:
        tree = Path(scratch) / "base"
        archive(repo, pair.base, tree)
        return prepare_job("workspace", pair, repo, tree, change, proposals)


def build_plan(pairs: dict[str, Pair], clients: Path) -> list[dict]:
    changes = {key: locate(pair) for key, pair in pairs.items()}
    proposals = bank(changes, clients)
    plan = []
    for library in sorted({pair.library for pair in pairs.values()}):
        chosen = {k: p for k, p in pairs.items() if p.library == library}
        pair = next(iter(chosen.values()))
        repo = pair.repo
        if {_git(repo, "rev-parse", "HEAD").strip()} != {p.base for p in chosen.values()} or _git(
            repo, "status", "--porcelain"
        ).strip():
            raise ValueError(f"{library} must be clean at the original base")
        for key, item in chosen.items():
            plan.append(prepare_job(key, item, repo, repo, changes[key], proposals))
    return plan


def execute(
    root: Path, plan_digest: str, job: dict, index: int, backend: BackendSelection, repo: Path
) -> dict:
    """No checkout, repair or retry. Each call owns fresh worktrees and a sealed bundle."""
    pair = Pair(**job["pair"])
    proposal = job["calls"][index]
    spec = ProbeSpec(**proposal["spec"])
    anchor = job["change"]
    task_id = f"client-{root.name}-{pair.head[:12]}-{index}"
    if backend.adapter is None or backend.profile != CONTAINER_PROFILE or not backend.image:
        raise ValueError("production container required")
    target = ", ".join(anchor["symbols"]) or anchor["path"]
    finding = Finding(
        file=anchor["path"],
        line=anchor["line"],
        claim=f"The change to {target} breaks the previous behavior of {spec.expression!r}.",
        failure_scenario=spec.setup,
        falsification_plan="Replay this call on both revisions.",
    )
    candidate = StoredCandidate(
        task_id=task_id,
        finding=finding,
        wealth=0.0,
        action="verify",
        alpha=0.1,
    )
    execution = execute_differential(
        repo,
        candidate,
        ReproSpec(test_body=""),
        LIMITS,
        base_sha=pair.base,
        head_sha=pair.head,
        repeats=REPEATS,
        adapter=backend.adapter,
        probe=spec,
        intent_policy=INTENT_POLICY_V61,
        contained_attempt_voids=True,
    )
    policy = certification_policy(REPEATS, backend.profile, intent_policy_version=INTENT_POLICY_V61)
    task = certification_task(
        task_id=task_id,
        repository_id=pair.library,
        merge_base_sha=pair.base,
        head_sha=pair.head,
        diff_digest=job["diff"],
        policy_source_sha=pair.base,
        policy=policy,
        review_policy_digest=plan_digest,
    )
    run = VerificationRun(
        execution=execution,
        gate_result=GateResult(finding=finding, wealth=0.0),
        spec=execution.executed_spec,
    )
    result = attempt_certification(
        task, policy, candidate, run, limits=LIMITS, bundle_root=root / pair.library
    )
    observation = execution.probe
    return {
        "unit": job["unit"],
        "index": index,
        "plan": plan_digest,
        "task": task_id,
        "image": backend.image.digest,
        "seconds": round(execution.elapsed_s, 2),
        "outcome": execution.outcome.value,
        "reason": execution.reason,
        "base": [r.outcome.value for r in execution.base_runs],
        "head": [r.outcome.value for r in execution.head_runs],
        "observation": asdict(observation) if observation else None,
        "certification": result.outcome,
        "why": result.reason,
        "receipt": result.receipt_digest,
        "bundle": str(result.bundle.path.relative_to(root)) if result.bundle else "",
    }


def run_plan(root: Path, plan: list[dict], workers: int, workspace: Path | None = None) -> None:
    root.mkdir(parents=True, exist_ok=False)
    frozen = "".join(json.dumps(job, sort_keys=True) + "\n" for job in plan)
    (root / "plan.jsonl").write_text(frozen)
    digest = _digest(frozen)
    print(f"Plan {digest} with {sum(len(j['calls']) for j in plan)} calls", flush=True)
    environments = {c["environment"] for job in plan for c in job["calls"]}
    variants = {}
    if "musl" in environments:
        musl = image_id("attest-observe-musl:1")
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", musl):
            raise ValueError("build attest-observe-musl:1 using the study Dockerfile")
        image = ContainerImage(musl, musl)
        variants["musl"] = BackendSelection(
            ContainerAdapter(image), CONTAINER_PROFILE, "musl", image
        )

    def replay_library(library: str) -> None:
        jobs = [j for j in plan if j["pair"]["library"] == library]
        pair = Pair(**jobs[0]["pair"])
        repo = workspace or pair.repo
        if not any(j["calls"] for j in jobs):
            print(library, "deferred, no relevant calls", flush=True)
            return
        if workspace:
            with tempfile.TemporaryDirectory() as scratch:
                tree = Path(scratch) / "base"
                archive(repo, pair.base, tree)
                backend = select_backend(tree, production=True)
        else:
            backend = select_backend(repo, production=True)
        backends = {"default": backend, **variants}
        local = root / library
        local.mkdir()
        for job in jobs:
            for index, call in enumerate(job["calls"]):
                chosen = backends[call["environment"]]
                row = execute(root, digest, job, index, chosen, repo)
                _append(local / "trials.jsonl", row)
                print(row["unit"], index, row["certification"], row["seconds"], flush=True)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(replay_library, sorted({j["pair"]["library"] for j in plan})))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    parser.add_argument("--repo", type=Path, help="review one committed single-hunk Python change")
    parser.add_argument("--base", help="base ref for --repo (default HEAD^)")
    parser.add_argument("--clients", type=Path, help="optional portfolio for --repo")
    args = parser.parse_args()
    if not re.fullmatch("[a-z0-9][a-z0-9-]{0,31}", args.run_id):
        parser.error("choose a fresh simple run id")
    if args.repo:
        repo = args.repo.resolve()
        job = plan_local(repo, args.base or "HEAD^", args.clients)
        run_plan(RUNS / args.run_id, [job], 1, repo)
    else:
        if args.clients or args.base:
            parser.error("--clients and --base require --repo")
        run_plan(
            RUNS / args.run_id, build_plan(read_pairs(), STUDY / "clients.jsonl"), args.workers
        )


if __name__ == "__main__":
    main()
