"""Measure generator coverage on the fixed D-300 development census, including refusals."""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import generator_pair_audit as g
import position_audit as old
from container_pairing import _append, _digest, _read_jsonl

HOME = g.CORPUS / "lazy-expansion"
PLAN = HOME / "plan.jsonl"
REGISTERED = "f8e7992bd4b7d919f51a6bb922426fb3dc369aa6bfb67615bd0f2cec6107333a"


def cohort():
    if _digest(old.PLAN.read_text()) != old.REGISTERED:
        raise ValueError("unknown source plan")
    cases = old.cases()
    for c, r in zip(cases, _read_jsonl(old.PLAN), strict=True):
        if _digest(c["head"]) != r["key"] or c["group"] != r["role"]:
            raise ValueError("different source population")
    return cases


def project(c):
    p, repo, reason = old.inputs(c)
    if reason:
        return dict(key=_digest(c["head"]), state=reason, requests=[])
    if p.head != c["head"] or p.base != c["base"]:
        raise ValueError("changed revision")
    try:
        return g.discover(p, repo)
    except g.Unobserved as exc:
        return dict(key=_digest(c["head"]), state=str(exc), requests=[])


def freeze():
    cases = cohort()
    HOME.mkdir()

    def group(lib):
        return {c["head"]: project(c) for c in cases if c["library"] == lib}

    with ThreadPoolExecutor(4) as pool:
        output = {
            key: row
            for rows in pool.map(group, sorted({c["library"] for c in cases}))
            for key, row in rows.items()
        }
    for c in cases:
        _append(PLAN, output[c["head"]])
    print(_digest(PLAN.read_text()), Counter(r["state"] for r in output.values()))


def evaluate(run):
    if _digest(PLAN.read_text()) != REGISTERED:
        raise ValueError("unregistered plan")
    target = HOME / "responses"
    if run:
        target.mkdir()
    states = Counter()
    results = []
    expected = set()
    for c, row in zip(cohort(), _read_jsonl(PLAN), strict=True):
        key = _digest(c["head"])
        states[row["state"]] += 1
        if row["key"] != key or bool(row["requests"]) != (row["state"] == "ready"):
            raise ValueError("wrong membership")
        if not row["requests"]:
            continue
        if project(c) != row or len(row["requests"]) > g.MAX_PAIRS:
            raise ValueError("different requests")
        p, repo, refusal = old.inputs(c)
        if refusal:
            raise ValueError("ineligible change")
        folder = target / key
        expected.add(folder)
        if run:
            folder.mkdir()
        ledger = g.Ledger(folder)
        task = "lazy-" + REGISTERED[:12] + "-" + key[:12]
        if run:
            g.run_relation_shadow(
                repo,
                task_id=task,
                base_sha=p.base,
                head_sha=p.head,
                limits=g.client.LIMITS,
                deadline=time.monotonic() + 300,
                ledger=ledger,
            )
        (entry,) = ledger.entries_strict()
        if any(
            entry[k] != v
            for k, v in dict(
                kind="relation_shadow",
                task_id=task,
                base_sha=p.base,
                head_sha=p.head,
                repeats=3,
                pair_cap=g.MAX_PAIRS,
            ).items()
        ):
            raise ValueError("incorrect execution")
        obs = entry["observations"]
        if len(obs) != len(row["requests"]) and not entry.get("reason"):
            raise ValueError("missing observations")
        for i, trial in enumerate(obs):
            planned = row["requests"][i]
            if planned["basis"] != trial["basis"] or planned["tests"] != trial["test_digests"]:
                raise ValueError("changed tests")
            if trial["basis"] == "base_generator" and trial["calls"]:
                raise ValueError("exposed argument")
            if trial["outcome"] != "deferred" and (
                trial["runs"] != 12
                or not trial.get("context")
                or not any(trial["executed_change"])
                or trial["base"] != ["value", "value"]
                or entry.get("executor_profile") != g.client.CONTAINER_PROFILE
            ):
                raise ValueError("invalid observation")
        results.append(
            dict(
                key=key,
                group=c["group"],
                reason=entry.get("reason"),
                ledger=_digest(ledger.path.read_text()),
                observations=[
                    {
                        k: t.get(k)
                        for k in (
                            "basis",
                            "outcome",
                            "reason",
                            "runs",
                            "base",
                            "head",
                            "executed_change",
                            "test_digests",
                        )
                    }
                    for t in obs
                ],
            )
        )
    if set(target.iterdir()) != expected:
        raise ValueError("different response inventory")
    print(
        json.dumps(
            dict(
                plan=REGISTERED,
                source=old.REGISTERED,
                changes=sum(states.values()),
                states=states,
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
