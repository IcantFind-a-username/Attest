"""One uniform, zero-model private strategy on the entire exposed D-311 census."""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

import development_policy as dev
from container_pairing import _digest, _git
from history_oracles import load, write
from maintenance_nodes import OUTSIDE
from usage_audit import CORPUS, client

from attest.review.ledger import Ledger
from attest.review.relation_shadow import MAX_PAIRS, REPEATS, SCHEMA, run_relation_shadow

HOME = CORPUS / "current-relations"
PLAN = HOME / "plan.json"
REGISTERED = "2aca56a44be44658afdb9051fd6345e595c64fd312fb98e98fe27c85ea1563f2"


def program():
    root = Path(__file__).resolve().parents[2] / "src" / "attest"
    files = {
        str(f.relative_to(root)): hashlib.sha256(f.read_bytes()).hexdigest()
        for f in root.rglob("*.py")
    }
    return _digest(json.dumps(files, sort_keys=True))


def cohort():
    if dev.t.digest(dev.PLAN) != dev.REGISTERED:
        raise ValueError("unknown development source")
    pairs, groups, late = dev.state.population()
    rows = []
    for (p, repo), r in zip(pairs.items(), load(dev.PLAN), strict=True):
        if asdict(p) != r["pair"] or _git(repo, "rev-parse", p.head + "^").strip() != p.base:
            raise ValueError("source identity changed")
        excluded = p.library == "itsdangerous" or any(
            OUTSIDE.search(f)
            for f in _git(repo, "diff", "--name-only", p.base, p.head).splitlines()
        )
        if excluded != (r["runtime"]["status"] == "scope"):
            raise ValueError("different scope")
        rows.append(dict(pair=asdict(p), key=_digest(p.head), excluded=excluded))
    if len(rows) != 225 or sum(r["excluded"] for r in rows) != 27 or MAX_PAIRS != 2 or REPEATS != 3:
        raise ValueError("unexpected policy or census")
    return (
        dict(
            source=dev.REGISTERED,
            code=program(),
            cap=MAX_PAIRS,
            repeats=REPEATS,
            seconds=300,
            rows=rows,
        ),
        pairs,
        groups,
        late,
    )


def freeze():
    plan, *_ = cohort()
    HOME.mkdir()
    write(PLAN, plan)
    print(dev.t.digest(PLAN), plan["code"], len(plan["rows"]))


def observe(folder, p, repo, run):
    task = "whole-" + REGISTERED[:16] + "-" + _digest(p.head)[:16]
    if run:
        folder.mkdir()
    ledger = Ledger(folder)
    if run:
        run_relation_shadow(
            repo,
            task_id=task,
            base_sha=p.base,
            head_sha=p.head,
            limits=client.LIMITS,
            deadline=time.monotonic() + 300,
            ledger=ledger,
        )
    (entry,) = ledger.entries_strict()
    fixed = dict(
        kind="relation_shadow",
        schema_version=SCHEMA,
        task_id=task,
        base_sha=p.base,
        head_sha=p.head,
        pair_cap=2,
        repeats=3,
    )
    if any(entry[k] != v for k, v in fixed.items()):
        raise ValueError("ledger identity drift")
    obs = entry["observations"]
    eligible = entry["eligible_pairs"]
    if len(obs) > 2 or (
        not entry.get("reason") and (eligible is None or len(obs) != min(2, eligible))
    ):
        raise ValueError("incomplete private run")
    if entry["unattempted"] != (None if eligible is None else eligible - len(obs)):
        raise ValueError("inconsistent budget")
    if entry["lost_agreement"] != sum(x["outcome"] == "lost_agreement" for x in obs):
        raise ValueError("inconsistent outcomes")
    for x in obs:
        if x["basis"] not in {"annotation", "base_operation", "base_repetition"} and x["calls"]:
            raise ValueError("unexpected private literals")
        if x["outcome"] not in {"agreement", "lost_agreement", "deferred"}:
            raise ValueError("unknown outcome")
        if x["outcome"] != "deferred" and (
            x["runs"] != 12
            or not x.get("context")
            or not any(x["executed_change"])
            or entry.get("executor_profile") != client.CONTAINER_PROFILE
            or x["base"] != ["value", "value"]
        ):
            raise ValueError("incomplete comparison")
    return dict(
        key=_digest(p.head),
        ledger=_digest(ledger.path.read_text()),
        reason=entry.get("reason"),
        unattempted=entry["unattempted"],
        observations=[
            {
                k: x.get(k)
                for k in (
                    "basis",
                    "runs",
                    "outcome",
                    "reason",
                    "base",
                    "head",
                    "test_digests",
                    "executed_change",
                )
            }
            for x in obs
        ],
    )


def evaluate(run):
    if dev.t.digest(PLAN) != REGISTERED:
        raise ValueError("unregistered policy")
    plan, pairs, groups, late = cohort()
    if plan != load(PLAN):
        raise ValueError("modified source or membership")
    dest = HOME / "results"
    if run:
        dest.mkdir()
    selected = {p: r for p, r in zip(pairs, plan["rows"], strict=True) if not r["excluded"]}

    def one(lib):
        return {
            p: observe(dest / row["key"], p, pairs[p], run)
            for p, row in selected.items()
            if p.library == lib
        }

    with ThreadPoolExecutor(2) as pool:
        results = {
            p: r
            for batch in pool.map(one, sorted({p.library for p in selected}))
            for p, r in batch.items()
        }
    if (
        set(results) != set(selected)
        or {x.name for x in dest.iterdir()} != {r["key"] for r in selected.values()}
        or program() != plan["code"]
    ):
        raise ValueError("incomplete review inventory")
    totals = defaultdict(Counter)
    reasons = Counter()
    rows = []
    for p in pairs:
        role = "recovered" if p in late else groups[p]
        result = results.get(p, dict(key=_digest(p.head), reason="scope", observations=[]))
        data = result["observations"]
        if result["reason"]:
            reasons[result["reason"]] += 1
        for section in ("all", role):
            row = totals[section]
            row["changes"] += 1
            row["with_attempt"] += bool(data)
            row["comparable"] += any(x["outcome"] != "deferred" for x in data)
            row["lost"] += any(x["outcome"] == "lost_agreement" for x in data)
            row["attempts"] += len(data)
            row["executions"] += sum(x["runs"] for x in data)
            row.update(x["outcome"] for x in data)
        rows.append(dict(role=role, **result))
    print(
        json.dumps(
            dict(
                plan=REGISTERED,
                code=plan["code"],
                totals=totals,
                reasons=reasons,
                rows=rows,
                major_recall=None,
                precision=None,
            ),
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "run", "audit"))
    cmd = parser.parse_args().action
    if cmd == "freeze":
        freeze()
    else:
        evaluate(cmd == "run")
