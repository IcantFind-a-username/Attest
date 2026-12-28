"""Freeze, execute and verify base-client probes. Private development measurements only."""

from __future__ import annotations

import argparse
import json
import re
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

import client_replay as client
import example_audit as previous
from client_score import check_bundle_inventory, index_trials, verify_trial
from container_pairing import _append, _digest, _git, _read_jsonl
from forward_replay import CORPUS, changes
from mutation_recall import REPOSITORIES
from runtime_contract_shadow import archive

from attest.review.usage_traces import Target, usage_traces

STUDY = CORPUS / "usage-traces"
PLAN = STUDY / "plan.jsonl"
TRIALS = STUDY / "trials"
LIMIT = 6


def population() -> dict[client.Pair, str]:
    groups = previous.population()
    previous.scan(CORPUS / "other")
    for library in sorted(REPOSITORIES):
        rows = _read_jsonl(CORPUS / "other" / library / "scan.jsonl")
        for row in rows[:8]:
            pair = client.Pair(library, row["base"], row["head"])
            groups[pair] = "secondary"
    if len({p.head for p in groups}) != 156:
        raise ValueError("missing or overlapping edge")
    return groups


def location(role: str) -> Path:
    return CORPUS / "other" if role == "secondary" else CORPUS


def build(pair: client.Pair, corpus: Path) -> dict:
    repo = corpus / pair.library / "repo"
    if repo.resolve() != repo or not all(
        re.fullmatch("[0-9a-f]{40}", x) for x in (pair.base, pair.head)
    ):
        raise ValueError("unsafe source")
    if _git(repo, "rev-parse", pair.head + "^").strip() != pair.base:
        raise ValueError("unexpected parent")
    old = previous.build(pair, corpus)
    jobs = [item["job"] for item in old["planned"] if "job" in item]
    with tempfile.TemporaryDirectory() as scratch:
        tree = Path(scratch).resolve() / "base"
        try:
            archive(repo, pair.base, tree)
        except ValueError:
            return {
                "pair": asdict(pair),
                "anchors": None,
                "clipped": False,
                "unreadable": None,
                "refused": "archive",
                "jobs": [],
            }
        anchors = changes(repo, pair, tree)
        plan = usage_traces(tree, [Target(a.path, a.line, a.symbols) for a in anchors])
    diff = _digest(pair.diff(repo=repo))
    for usage in plan.calls:
        jobs.append(
            {
                "pair": asdict(pair),
                "diff": diff,
                "change": asdict(usage.target),
                "calls": [asdict(client.Call(usage.spec, "default", (usage.source,)))],
            }
        )
    for i, job in enumerate(jobs):
        job["unit"] = f"{pair.head}-{i}"
    return {
        "pair": asdict(pair),
        "anchors": len(anchors),
        "clipped": plan.clipped or len(jobs) > LIMIT,
        "unreadable": plan.unreadable,
        "jobs": jobs[:LIMIT],
    }


def freeze() -> None:
    groups = population()
    STUDY.mkdir(exist_ok=False)
    for pair, role in groups.items():
        row = build(pair, location(role))
        _append(PLAN, row)
        print(pair.library, pair.head[:10], len(row["jobs"]), flush=True)
    print(_digest(PLAN.read_text()))


def read(digest: str) -> list[dict]:
    rows = _read_jsonl(PLAN)
    if _digest(PLAN.read_text()) != digest or [r["pair"] for r in rows] != [
        asdict(p) for p in population()
    ]:
        raise ValueError("plan or sample drift")
    return rows


def execute(digest: str) -> None:
    groups = population()
    rows = read(digest)
    TRIALS.mkdir(exist_ok=False)

    def library(name: str) -> None:
        for row in rows:
            if row["pair"]["library"] != name or not row["jobs"]:
                continue
            pair = client.Pair(**row["pair"])
            corpus = location(groups[pair])
            repo = corpus / name / "repo"
            if json.loads(json.dumps(build(pair, corpus))) != row:
                raise ValueError("planned calls changed")
            with tempfile.TemporaryDirectory() as scratch:
                tree = Path(scratch) / "base"
                archive(repo, pair.base, tree)
                backend = client.select_backend(tree, production=True, remaining_s=240)
            for job in row["jobs"]:
                root = TRIALS / job["unit"]
                (root / name).mkdir(parents=True, exist_ok=False)
                if backend.adapter is None:
                    trial = {
                        "unit": job["unit"],
                        "index": 0,
                        "plan": digest,
                        "certification": "backend_unavailable",
                        "receipt": "",
                        "bundle": "",
                    }
                else:
                    trial = client.execute(root, digest, job, 0, backend, repo)
                _append(root / "trials.jsonl", trial)
                print(name, job["unit"][:12], trial["certification"], flush=True)

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(library, sorted({p.library for p in groups})))


def audit(digest: str) -> dict:
    groups = population()
    rows = read(digest)
    expected = {TRIALS / j["unit"] for r in rows for j in r["jobs"]}
    if not expected or expected != set(TRIALS.iterdir()):
        raise ValueError("trial directory drift")
    results = []
    for row in rows:
        pair = client.Pair(**row["pair"])
        detail = []
        for job in row["jobs"]:
            root = TRIALS / job["unit"]
            trials = _read_jsonl(root / "trials.jsonl")
            index_trials([job], trials, digest)
            check_bundle_inventory(root, trials)
            (trial,) = trials
            status = trial["certification"]
            item = {
                "source": job["calls"][0]["sources"][0],
                "status": status,
                "outcome": trial.get("outcome"),
                "seconds": trial.get("seconds"),
                "base": trial.get("base", []),
                "head": trial.get("head", []),
            }
            if status == "accepted":
                # Never use the location-only result as semantic credit.
                verify_trial(root, pair, job, trial, job["change"])
                item["sealed"] = trial["receipt"]
            detail.append(item)
        results.append(
            {
                **row["pair"],
                "role": groups[pair],
                "refused": row.get("refused"),
                "clipped": row["clipped"],
                "unreadable": row["unreadable"],
                "trials": detail,
            }
        )
    totals = {}
    for role in sorted(set(groups.values())):
        edges = [r for r in results if r["role"] == role]
        trials = [t for r in edges for t in r["trials"]]
        totals[role] = {
            "edges": len(edges),
            "planned": sum(bool(r["trials"]) for r in edges),
            "prior": sum(
                any(t["source"] in ("base_example", "base_repetition") for t in r["trials"])
                for r in edges
            ),
            "sealed_edges": sum(any("sealed" in t for t in r["trials"]) for r in edges),
            "states": dict(Counter(t["status"] for t in trials)),
            "calls": len(trials),
        }
    return {"plan": digest, "totals": totals, "edges": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["freeze", "run", "audit"])
    parser.add_argument("--digest", default="")
    args = parser.parse_args()
    if args.action == "freeze":
        freeze()
    elif args.action == "run":
        execute(args.digest)
    else:
        print(json.dumps(audit(args.digest), sort_keys=True, indent=2))
