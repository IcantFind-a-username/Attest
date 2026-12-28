"""Read the two development inventories and recheck every confirmation without label export."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from container_pairing import _git, _read_jsonl
from example_audit import CORPUS, population
from forward_oracles import same_node

ROOT = Path(__file__).resolve().parents[2] / ".attest/corpora/forward-window"
OLDER = ROOT / "individual"
REFS = {
    "maintenance.json": "8fbda578a98823ab63302456c80502534210436e834324b895c6c2e665ce883a",
    "brackets.json": "6d68c0fdce5fd4eb5a58ff6f2fb88812dc9e93e8d39b2eb37174fd6f0ceae203",
    "individual/plan.json": "bad5571c65d12e9c7bee145e11d4c1c5307a07666feeceb03c064082e5037864",
}


def load(path: Path) -> dict:
    return json.loads(path.read_bytes())


def read(path: str):
    raw = (ROOT / path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != REFS[path]:
        raise ValueError("different study")
    return json.loads(raw)


def confirmed(job: dict, case: dict) -> bool:
    repo = ROOT / job["lib"]
    sides = {"base": case["base"], "head": case["head"], "parent": job["base"], "fix": job["head"]}
    if any(not re.fullmatch("[a-f0-9]{40}", r) for r in sides.values()):
        raise ValueError("invalid revision")
    for left, right in (("base", "head"), ("parent", "fix")):
        if _git(repo, "rev-parse", sides[right] + "^").strip() != sides[left]:
            raise ValueError("no direct edge")
    path = OLDER / "replicate" / job["head"]
    node = case["node"]
    if node.split("[", 1)[0] not in job["targets"]:
        raise ValueError("unselected node")
    rounds = []
    for i in range(3):
        records = {key: load(path / f"{i}-{key}.json") for key in sides}
        if any(records[s].get("revision") != sha for s, sha in sides.items()):
            raise ValueError("different replay")
        rounds.append(
            same_node(records, node)
            and all(set(r.get("rows", {})) == {node} for r in records.values())
        )
    outcome = load(path / "status.json")
    if outcome != {"passes": rounds, "fix": job["head"]}:
        raise ValueError("invalid witness summary")
    return all(rounds)


def check_window(earlier: bool) -> dict:
    jobs = read("individual/plan.json" if earlier else "maintenance.json")
    path = OLDER / "outcomes" if earlier else ROOT / "boundary"
    if len({j["head"] for j in jobs}) != len(jobs) or {p.name for p in path.iterdir()} != {
        j["head"] for j in jobs
    }:
        raise ValueError("trial drift")
    primary = {p.head for p in population()}
    secondary = {r["head"] for f in (CORPUS / "other").glob("*/scan.jsonl") for r in _read_jsonl(f)}
    if len(primary) != 92 or len(secondary) != 1844:
        raise ValueError("incomplete reference inventory")
    cases = Counter()
    libraries = Counter()
    execution = Counter()
    kept = set()
    matching = 0
    expected = set()
    for job in jobs:
        root = path / job["head"]
        result = load(root / "status.json")
        if result["fix"] != job["head"] or result["lib"] != job["lib"]:
            raise ValueError("wrong revision")
        cases[result["reason"]] += 1
        records = list(root.glob("?" * 40 + ".json"))
        if len(records) != result["runs" if earlier else "attempts"]:
            raise ValueError("missing run")
        if earlier:
            matching += int(result["node_count"] > 0)
        else:
            directory = ROOT / "initial" / job["head"]
            initial = load(directory / "status.json")
            matching += bool(initial["nodes"])
            if job["targets"]:
                records.extend([directory / "parent.json", directory / "fix.json"])
        execution.update(str(load(f).get("exit")) for f in records)
        if result["reason"] == "boundary":
            if not earlier:
                raise ValueError("unexpected late-window boundary")
            expected.add(job["head"])
            if confirmed(job, result):
                if result["head"] not in kept:
                    libraries[job["lib"]] += 1
                kept.add(result["head"])
    if earlier and {p.name for p in (OLDER / "replicate").iterdir()} != expected:
        raise ValueError("missing or extra confirmations")
    return {
        "candidates": len(jobs),
        "selected": sum(bool(j["targets"]) for j in jobs),
        "matching": matching,
        "discovery": dict(cases),
        "exit_codes": dict(execution),
        "confirmation_runs": 12 * len(expected),
        "stable_by_repository": dict(libraries),
        "distinct_stable": len(kept),
        "already_in_92": len(primary & kept),
        "already_in_1844": len(secondary & kept),
        "outside_prior_heads": len(kept - primary - secondary),
    }


def audit() -> dict:
    latest = _read_jsonl(ROOT / "inventory.jsonl")
    older = _read_jsonl(ROOT / "older-inventory.jsonl")
    if len(latest) != 291 or len(older) != 1602 or len(read("brackets.json")) != 98:
        raise ValueError("inventory drift")
    return {
        "versions": {p.stem: p.read_text().strip() for p in ROOT.glob("*.ref")},
        "later": {"inventory": dict(Counter(x["status"] for x in latest)), **check_window(False)},
        "earlier": {"inventory": dict(Counter(x["status"] for x in older)), **check_window(True)},
        "model_calls": 0,
        "reviews": 0,
        "precision": None,
        "recall": None,
        "qualified_major_defects": 0,
    }


if __name__ == "__main__":
    print(json.dumps(audit(), sort_keys=True, indent=2))
