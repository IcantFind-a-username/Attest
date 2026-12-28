"""Validate the shipped opt-in copy rules against exposed development histories."""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from container_pairing import _append, _digest, _git, _read_jsonl
from copy_audit import population
from maintenance_nodes import OUTSIDE
from position_audit import identify
from usage_audit import CORPUS, client

from attest.review.callback_pairs import callback_pairs
from attest.review.client_pairs import from_clients
from attest.review.ledger import Ledger
from attest.review.position_pairs import position_pairs
from attest.review.relation_shadow import (
    MAX_PAIRS,
    Unobserved,
    _plan,
    _revision,
    run_relation_shadow,
)
from attest.review.state_pairs import state_pairs

HOME = CORPUS / "state-pairs"
PLAN = HOME / "requests.jsonl"
REGISTERED = "846d32ae186141269cd46908d6659631a36d6cce0db1eaf5e7e6fa05893a82ea"


def discover(p, repo):
    result = dict(key=_digest(p.head), requests=[])
    if p.library == "itsdangerous" or any(
        OUTSIDE.search(n) for n in _git(repo, "diff", "--name-only", p.base, p.head).splitlines()
    ):
        return dict(result, state="scope")
    windows = []
    callbacks = []
    sites = []
    pairs, _, skipped = _plan(
        repo, p.base, p.head, clients=windows, callbacks=callbacks, states=sites
    )
    result.update(skipped=skipped)
    if not sites:
        return dict(result, state="no_site")
    if len(pairs) >= MAX_PAIRS:
        return dict(result, state="full")
    try:
        with _revision(repo, p.base) as old:
            if windows:
                pairs.extend(from_clients(old, windows, pairs)[0])
                if len(pairs) < MAX_PAIRS:
                    pairs.extend(position_pairs(old, windows, MAX_PAIRS - len(pairs))[0])
            if callbacks and len(pairs) < MAX_PAIRS:
                pairs.extend(callback_pairs(old, callbacks)[0])
            if len(pairs) >= MAX_PAIRS:
                return dict(result, state="full")
            extra, limit, errors = state_pairs(old, sites)
            result.update(limit=limit, errors=errors)
            if not extra:
                return dict(result, state="no_example")
            result.update(requests=[dict(basis=x.basis, tests=identify(x)) for x in pairs + extra])
            return dict(result, state="ready")
    except Unobserved as exc:
        return dict(result, state=str(exc))


def freeze():
    pairs, _, _ = population()
    HOME.mkdir(exist_ok=False)

    def bylib(name):
        return {p: discover(p, r) for p, r in pairs.items() if p.library == name}

    with ThreadPoolExecutor(3) as pool:
        result = {
            p: r
            for group in pool.map(bylib, sorted({p.library for p in pairs}))
            for p, r in group.items()
        }
    for p in pairs:
        _append(PLAN, result[p])
    print(_digest(PLAN.read_text()), Counter(r["state"] for r in result.values()))


def evaluate(execute):
    if _digest(PLAN.read_text()) != REGISTERED:
        raise ValueError("different requests")
    records = _read_jsonl(PLAN)
    pairs, _, _ = population()
    target = HOME / "responses"
    if execute:
        target.mkdir(exist_ok=False)
    expected = set()
    results = []
    for (p, repo), r in zip(pairs.items(), records, strict=True):
        if r["key"] != _digest(p.head) or bool(r["requests"]) != (r["state"] == "ready"):
            raise ValueError("wrong cohort")
        if not r["requests"]:
            continue
        if discover(p, repo) != r or len(r["requests"]) > MAX_PAIRS:
            raise ValueError("wrong planner")
        folder = target / r["key"]
        expected.add(folder)
        if execute:
            folder.mkdir()
        ledger = Ledger(folder)
        task = "state-" + REGISTERED[:12] + "-" + r["key"][:12]
        if execute:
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
        if (
            entry["task_id"] != task
            or entry["base_sha"] != p.base
            or entry["head_sha"] != p.head
            or entry["kind"] != "relation_shadow"
            or entry["pair_cap"] != MAX_PAIRS
            or entry["repeats"] != 3
        ):
            raise ValueError("unexpected identity")
        data = entry["observations"]
        if len(data) != len(r["requests"]) and not entry.get("reason"):
            raise ValueError("missing outcome")
        for i, obs in enumerate(data):
            item = r["requests"][i]
            if item["basis"] != obs["basis"] or item["tests"] != obs["test_digests"]:
                raise ValueError("different calls")
            if obs["basis"] == "base_copy" and obs["calls"]:
                raise ValueError("copied private data")
            if obs["outcome"] != "deferred" and (
                obs["runs"] != 12
                or not obs["context"]
                or not any(obs["executed_change"])
                or obs["base"] != ["value", "value"]
                or entry.get("executor_profile") != client.CONTAINER_PROFILE
            ):
                raise ValueError("incomplete run")
        results.append(
            dict(
                key=r["key"],
                reason=entry.get("reason"),
                ledger=_digest(ledger.path.read_text()),
                observations=[
                    {
                        k: o.get(k)
                        for k in (
                            "basis",
                            "runs",
                            "outcome",
                            "reason",
                            "executed_change",
                            "base",
                            "head",
                            "test_digests",
                        )
                    }
                    for o in data
                ],
            )
        )
    if set(target.iterdir()) != expected:
        raise ValueError("unexpected response")
    print(
        json.dumps(
            dict(
                plan=REGISTERED,
                changes=len(records),
                states=Counter(r["state"] for r in records),
                results=results,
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
