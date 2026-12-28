"""Uniform development replay of all current opted-in relation families."""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import joint_policy as j
import sequence_audit as source
from container_pairing import _append, _digest, _git, _read_jsonl
from maintenance_nodes import OUTSIDE
from position_audit import identify
from usage_audit import CORPUS, client

from attest.review.callback_pairs import callback_pairs
from attest.review.client_pairs import from_clients
from attest.review.config import resolve_review_policy
from attest.review.diffs import resolve_merge_base
from attest.review.ledger import Ledger
from attest.review.position_pairs import position_pairs
from attest.review.relation_shadow import (
    MAX_PAIRS,
    Unobserved,
    _plan,
    _revision,
    run_relation_shadow,
)

HOME = CORPUS / "private-portfolio"
PLAN = HOME / "requests.jsonl"
REGISTERED = "dbde7b8e8915e1799f041b8136f79e1cd6d1e276a6d526be2ca62c8b1f70d1b1"


def project(pair, repo):
    result = dict(key=_digest(pair.head), requests=[], runtime=None, eligible=None)
    if pair.library == "itsdangerous" or any(
        OUTSIDE.search(f)
        for f in _git(repo, "diff", "--name-only", pair.base, pair.head).splitlines()
    ):
        return dict(result, state="scope")
    if resolve_merge_base(repo, pair.base, pair.head) != pair.base:
        return dict(result, state="no_base")
    if not resolve_review_policy(repo, pair.base, None).config.enabled:
        return dict(result, state="disabled")
    windows = []
    callbacks = []
    pairs, _, skipped = _plan(repo, pair.base, pair.head, clients=windows, callbacks=callbacks)
    result.update(skipped=skipped)
    try:
        if not pairs and not windows and not callbacks:
            return dict(result, state="empty", eligible=0)
        with _revision(repo, pair.base) as old:
            if windows and len(pairs) < MAX_PAIRS:
                pairs.extend(from_clients(old, windows, pairs)[0])
                if len(pairs) < MAX_PAIRS:
                    pairs.extend(position_pairs(old, windows, MAX_PAIRS - len(pairs))[0])
            if callbacks and len(pairs) < MAX_PAIRS:
                pairs.extend(callback_pairs(old, callbacks)[0])
            result.update(
                eligible=len(pairs),
                requests=[dict(basis=q.basis, tests=identify(q)) for q in pairs[:MAX_PAIRS]],
            )
            if not pairs:
                return dict(result, state="empty")
            result.update(runtime=j.runtime(old))
    except Unobserved as exc:
        return dict(result, state=str(exc))
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        return dict(result, state="unavailable", failure=type(exc).__name__)
    return dict(result, state="ready" if result["runtime"].get("image") else "no_runtime")


def freeze():
    pairs, _, _ = source.population()
    HOME.mkdir(exist_ok=False)

    def each(name):
        return {p: project(p, repo) for p, repo in pairs.items() if p.library == name}

    with ThreadPoolExecutor(3) as pool:
        keyed = {
            p: r
            for group in pool.map(each, sorted({p.library for p in pairs}))
            for p, r in group.items()
        }
    for p in pairs:
        _append(PLAN, keyed[p])
    print(
        _digest(PLAN.read_text()),
        Counter(r["state"] for r in keyed.values()),
        sum(len(r["requests"]) for r in keyed.values()),
    )


def observe(root, record, pair, repo, execute):
    task = "private-" + REGISTERED[:16] + "-" + record["key"][:16]
    ledger = Ledger(root)
    if execute:
        root.mkdir(exist_ok=False)
        image = record["runtime"]["image"]
        backend = client.ContainerAdapter(client.ContainerImage(image, image))
        run_relation_shadow(
            repo,
            task_id=task,
            base_sha=pair.base,
            head_sha=pair.head,
            limits=client.LIMITS,
            deadline=time.monotonic() + 300,
            ledger=ledger,
            adapter=backend,
        )
    (entry,) = ledger.entries_strict()
    if (
        entry["task_id"] != task
        or entry["base_sha"] != pair.base
        or entry["head_sha"] != pair.head
        or entry["kind"] != "relation_shadow"
        or entry["pair_cap"] != MAX_PAIRS
        or entry["repeats"] != 3
    ):
        raise ValueError("wrong call context")
    observed = entry["observations"]
    if not entry.get("reason") and (
        len(observed) != len(record["requests"]) or entry["eligible_pairs"] != record["eligible"]
    ):
        raise ValueError("missing planned work")
    projected = []
    for i, obs in enumerate(observed):
        ref = record["requests"][i]
        if ref["basis"] != obs["basis"] or ref["tests"] != obs["test_digests"]:
            raise ValueError("different calls")
        if obs["basis"] in {"annotation", "base_operation", "base_repetition"}:
            # These are synthesized constants, never the client- or example-derived arms.
            earlier, _, _ = _plan(repo, pair.base, pair.head)
            if (
                i >= len(earlier)
                or earlier[i].basis != ref["basis"]
                or identify(earlier[i]) != ref["tests"]
                or obs["calls"] != list(earlier[i].calls)
            ):
                raise ValueError("nonstandard public call")
        elif obs["calls"]:
            raise ValueError("unredacted client")
        if obs["outcome"] != "deferred" and (
            obs["runs"] != 12
            or not obs["context"]
            or not any(obs["executed_change"])
            or entry.get("executor_profile") != client.CONTAINER_PROFILE
            or obs["base"] != ["value", "value"]
        ):
            raise ValueError("incomplete evidence")
        projected.append(
            {
                k: obs.get(k)
                for k in ("basis", "outcome", "runs", "reason", "base", "head", "executed_change")
            }
        )
    return dict(
        ledger=_digest(ledger.path.read_text()), observations=projected, reason=entry.get("reason")
    )


def run(execute, *, resume=False):
    if _digest(PLAN.read_text()) != REGISTERED:
        raise ValueError("plan drift")
    pairs, roles, recovered = source.population()
    entries = _read_jsonl(PLAN)
    target = HOME / "attempts"
    if execute:
        target.mkdir(exist_ok=resume)
        if resume:
            prefix = [target / r["key"] for r in entries if r["state"] == "ready"][:2]
            if set(target.iterdir()) != set(prefix):
                raise ValueError("unexpected checkpoint")
    paths = set()
    results = []
    for (p, repo), row in zip(pairs.items(), entries, strict=True):
        if row["key"] != _digest(p.head):
            raise ValueError("different cohort")
        item = dict(**row, original=roles.get(p), recovered=p in recovered, observations=[])
        if row["state"] == "ready":
            root = target / row["key"]
            paths.add(root)
            item.update(observe(root, row, p, repo, execute and not (resume and root.exists())))
        results.append(item)
    if paths != set(target.iterdir()):
        raise ValueError("unexpected ledger")
    if execute:
        return
    totals = {}
    for group in ("all", "boundary", "recovered", "survival", "repair", "extra"):
        subset = [
            r
            for r in results
            if group == "all"
            or group
            == (
                "recovered"
                if r["recovered"]
                else "extra"
                if r["original"] in ("secondary", "additional")
                else r["original"]
            )
        ]
        totals[group] = dict(
            changes=len(subset),
            population=Counter(r["state"] for r in subset),
            runtime=Counter(r["runtime"]["status"] for r in subset if r["runtime"]),
            proposed=sum(len(r["requests"]) for r in subset),
            outcomes=Counter(o["outcome"] for r in subset for o in r["observations"]),
            comparable_changes=sum(
                any(o["outcome"] != "deferred" for o in r["observations"]) for r in subset
            ),
            changed_agreements=sum(
                any(o["outcome"] == "lost_agreement" for o in r["observations"]) for r in subset
            ),
        )
    if sum(t["changes"] for g, t in totals.items() if g != "all") != 225:
        raise ValueError("lost role")
    print(
        json.dumps(
            dict(
                plan=REGISTERED, totals=totals, entries=results, precision=None, major_recall=None
            ),
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "run", "audit", "resume"))
    action = parser.parse_args().action
    if action == "freeze":
        freeze()
    else:
        run(action in ("run", "resume"), resume=action == "resume")
