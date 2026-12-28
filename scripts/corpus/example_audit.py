"""Paired-input transfer study. Run the private shadow and certify variants separately."""

from __future__ import annotations

import argparse
import json
import tempfile
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path

import client_replay as client
from client_score import check_bundle_inventory, index_trials, verify_trial
from container_pairing import _append, _digest, _git, _read_jsonl
from forward_replay import CORPUS, INPUTS, cohort
from mutation_recall import REPOSITORIES
from runtime_contract_shadow import archive

from attest.review.ledger import Ledger
from attest.review.probe import probe_test_body
from attest.review.relation_shadow import MAX_PAIRS, _plan, run_relation_shadow


def population() -> dict[client.Pair, str]:
    return {**cohort("transfer"), **cohort("survival")}


def scan(root: Path, *, prepare: bool = False) -> tuple[dict[client.Pair, str], dict]:
    """All remaining D-135 changes in the eight repositories. Never infer labels."""
    previous = {p.head for p in population()}
    refs = json.loads((INPUTS / "2026-09-05-forward-pairs.json").read_text())["pairs"]
    chosen = {}
    counts = {}
    for lib in sorted(REPOSITORIES):
        heads = sorted(
            {
                r["fix"]
                for r in refs
                if r["repo"] == lib and not r["resolved"] and r["fix"] not in previous
            }
        )
        file = root / lib / "scan.jsonl"
        if prepare:
            repo = root / lib / "repo"
            if repo.resolve() != repo or file.exists():
                raise ValueError("use a clean local corpus directory")
            eligible = 0
            for head in heads:
                base = _git(repo, "rev-parse", "--verify", head + "^").strip()
                pairs, files, skipped = _plan(repo, base, head)
                variants = [p.symbol for p in pairs[:MAX_PAIRS] if p.family == "iterator"]
                eligible += bool(variants)
                _append(
                    file,
                    {
                        "library": lib,
                        "head": head,
                        "base": base,
                        "files": files,
                        "skipped": skipped,
                        "eligible": bool(variants),
                        "selected": bool(variants) and eligible <= 8,
                        "variants": variants,
                    },
                )
        rows = _read_jsonl(file)
        if [r["head"] for r in rows] != heads:
            raise ValueError(f"incomplete scan for {lib}")
        eligible = 0
        for row in rows:
            if row["library"] != lib or (
                "missing" not in row and row["eligible"] != bool(row["variants"])
            ):
                raise ValueError("invalid scan row")
            if row.get("eligible"):
                eligible += 1
                if row["selected"] != (eligible <= 8):
                    raise ValueError("incorrect sampling order")
                if eligible <= 8:
                    chosen[client.Pair(lib, row["base"], row["head"])] = "unlabelled"
        counts[lib] = {
            "scanned": len(rows),
            "eligible": eligible,
            "selected": min(8, eligible),
            "missing": sum("missing" in r for r in rows),
        }
    return chosen, counts


def build(edge: client.Pair, corpus: Path = CORPUS) -> dict:
    repo = corpus / edge.library / "repo"
    if repo.resolve() != repo or _git(repo, "rev-parse", edge.head + "^").strip() != edge.base:
        raise ValueError("invalid local pair")
    pairs, files, skipped = _plan(repo, edge.base, edge.head)
    planned = []
    for i, pair in enumerate(pairs[:MAX_PAIRS]):
        item = {
            "path": pair.path,
            "symbol": pair.symbol,
            "basis": pair.basis,
            "family": pair.family,
            "digests": [_digest(probe_test_body(pair.probe(k))) for k in (0, 1)],
        }
        if pair.family == "iterator":
            call = client.Call(pair.probe(1), "default", (pair.basis,))
            item["job"] = {
                "unit": f"{edge.head}-{i}",
                "pair": asdict(edge),
                "diff": _digest(edge.diff(repo=repo)),
                "change": asdict(client.Change(pair.path, pair.changed[0], (pair.symbol,))),
                "calls": [asdict(call)],
            }
        planned.append(item)
    return {
        "edge": asdict(edge),
        "files": files,
        "skipped": skipped,
        "eligible": len(pairs),
        "planned": planned,
    }


def freeze(corpus: Path, groups: dict[client.Pair, str]) -> None:
    rows = [build(p, corpus) for p in groups]
    folder = corpus / "iterable-examples"
    content = "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)
    folder.mkdir(exist_ok=False)
    (folder / "plan.jsonl").write_text(content)
    print(_digest(content), len(rows), sum(len(r["planned"]) for r in rows))


def read_plan(digest: str, folder: Path, groups: dict[client.Pair, str]) -> list[dict]:
    path = folder / "plan.jsonl"
    if _digest(path.read_text()) != digest:
        raise ValueError("changed plan")
    rows = _read_jsonl(path)
    if [r["edge"] for r in rows] != [asdict(p) for p in groups]:
        raise ValueError("changed population")
    return rows


def run(digest: str, corpus: Path, groups: dict[client.Pair, str]) -> None:
    folder = corpus / "iterable-examples"
    rows = read_plan(digest, folder, groups)
    if any(json.loads(json.dumps(build(client.Pair(**r["edge"]), corpus))) != r for r in rows):
        raise ValueError("planner drift")
    trials = folder / "trials"
    trials.mkdir(exist_ok=False)
    for row in rows:
        edge = client.Pair(**row["edge"])
        repo = corpus / edge.library / "repo"
        run_relation_shadow(
            repo,
            task_id="iterable-" + edge.head[:16],
            base_sha=edge.base,
            head_sha=edge.head,
            limits=client.LIMITS,
            deadline=time.monotonic() + 600,
            ledger=Ledger(folder),
        )
        # The supplied calls were fixed before the shadow ran. No selection on its outcome.
        for item in row["planned"]:
            if "job" not in item:
                continue
            job = item["job"]
            root = trials / job["unit"]
            (root / edge.library).mkdir(parents=True, exist_ok=False)
            with tempfile.TemporaryDirectory() as tmp:
                tree = Path(tmp) / "base"
                archive(repo, edge.base, tree)
                backend = client.select_backend(tree, production=True, remaining_s=240)
            if backend.adapter is None:
                result = {
                    "index": 0,
                    "unit": job["unit"],
                    "plan": digest,
                    "certification": "backend_unavailable",
                    "receipt": "",
                    "bundle": "",
                }
            else:
                result = client.execute(root, digest, job, 0, backend, repo)
            _append(root / "trials.jsonl", result)
            print(edge.library, edge.head[:10], item["basis"], result["certification"], flush=True)


def audit(digest: str, corpus: Path, groups: dict[client.Pair, str]) -> dict:
    folder = corpus / "iterable-examples"
    plans = read_plan(digest, folder, groups)
    records = _read_jsonl(Ledger(folder).path)
    results = []
    folders = set()
    for row, record in zip(plans, records, strict=True):
        edge = client.Pair(**row["edge"])
        if (record["base_sha"], record["head_sha"], record["eligible_pairs"]) != (
            edge.base,
            edge.head,
            row["eligible"],
        ):
            raise ValueError("unmatched shadow record")
        if record["lost_agreement"] != sum(
            o["outcome"] == "lost_agreement" for o in record["observations"]
        ):
            raise ValueError("inconsistent lost agreement count")
        details = []
        for item, observation in zip(row["planned"], record["observations"], strict=True):
            if (item["path"], item["symbol"], item["basis"], item["digests"]) != (
                observation["path"],
                observation["symbol"],
                observation["basis"],
                observation["test_digests"],
            ):
                raise ValueError("unplanned observation")
            outcome = observation["outcome"]
            if outcome not in {"agreement", "lost_agreement", "deferred"}:
                raise ValueError("unknown outcome")
            if item["basis"] == "base_example" and observation["calls"]:
                raise ValueError("unredacted example")
            if outcome != "deferred" and (
                observation["runs"] != 12
                or observation.get("base") != ["value", "value"]
                or not any(observation.get("executed_change", ()))
            ):
                raise ValueError("incomplete observation")
            detail = {
                "path": item["path"],
                "symbol": item["symbol"],
                "basis": item["basis"],
                "shadow": outcome,
                "reason": observation.get("reason"),
                "runs": observation["runs"],
                "head_labels": observation.get("head", []),
            }
            if "job" in item:
                job = item["job"]
                root = folder / "trials" / job["unit"]
                folders.add(root)
                trials = _read_jsonl(root / "trials.jsonl")
                index_trials([job], trials, digest)
                check_bundle_inventory(root, trials)
                (trial,) = trials
                detail["certification"] = trial["certification"]
                if trial["certification"] == "accepted":
                    verify_trial(root, edge, job, trial, job["change"])
                    detail["sealed_receipt"] = trial["receipt"]
            details.append(detail)
        results.append(
            {
                **row["edge"],
                "role": groups[edge],
                "planned": len(details),
                "eligible": row["eligible"],
                "details": details,
            }
        )
    if folders != set((folder / "trials").iterdir()):
        raise ValueError("unexpected trials")
    totals = {}
    for role in sorted(set(groups.values())):
        selected = [r for r in results if r["role"] == role]
        details = [o for r in selected for o in r["details"]]
        totals[role] = {
            "edges": len(selected),
            "with_pairs": sum(bool(r["planned"]) for r in selected),
            "with_comparison": sum(
                any(o["shadow"] != "deferred" for o in r["details"]) for r in selected
            ),
            "with_receipt": sum(any("sealed_receipt" in o for o in r["details"]) for r in selected),
            "shadow": dict(Counter(o["shadow"] for o in details)),
            "variant": dict(Counter(o["certification"] for o in details if "certification" in o)),
        }
    return {"plan": digest, "totals": totals, "edges": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "run", "audit"))
    parser.add_argument("--digest")
    parser.add_argument("--secondary", action="store_true")
    parser.add_argument("--prepare-scan", action="store_true")
    args = parser.parse_args()
    corpus = CORPUS / "other" if args.secondary else CORPUS
    if args.prepare_scan and (not args.secondary or args.action != "freeze"):
        parser.error("--prepare-scan is for freeze --secondary only")
    groups, counts = (
        scan(corpus, prepare=args.prepare_scan) if args.secondary else (population(), {})
    )
    if args.action == "freeze":
        freeze(corpus, groups)
    elif not args.digest:
        parser.error("provide the frozen plan digest")
    elif args.action == "run":
        run(args.digest, corpus, groups)
    else:
        report = audit(args.digest, corpus, groups)
        if args.secondary:
            report["scan"] = counts
        print(json.dumps(report, indent=2, sort_keys=True))
