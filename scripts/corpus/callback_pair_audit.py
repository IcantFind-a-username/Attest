"""Evaluate opt-in callback selection and the ordinary private runner on exposed data."""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from container_pairing import _append, _digest, _git, _read_jsonl
from maintenance_nodes import OUTSIDE
from position_audit import identify
from usage_audit import CORPUS, client, location, population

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

HOME = CORPUS / "callback-pairs"
PLAN = HOME / "requests.jsonl"
REGISTERED = "cfb3ceb3c16b96c82c8ccbe5dab6646e8eef29f5220769ddf3d625c289fb727e"


def discover(item):
    p, role = item
    repo = location(role) / p.library / "repo"
    result = dict(key=_digest(p.head), role=role, requests=[])
    if p.library == "itsdangerous" or any(
        OUTSIDE.search(f) for f in _git(repo, "diff", "--name-only", p.base, p.head).splitlines()
    ):
        return dict(result, state="scope")
    windows = []
    callbacks = []
    pairs, _, skipped = _plan(repo, p.base, p.head, clients=windows, callbacks=callbacks)
    result.update(skipped=skipped)
    if not callbacks:
        return dict(result, state="no_site")
    if len(pairs) >= MAX_PAIRS:
        return dict(result, state="prior")
    try:
        with _revision(repo, p.base) as old:
            if windows:
                pairs.extend(from_clients(old, windows, pairs)[0])
                if len(pairs) < MAX_PAIRS:
                    pairs.extend(position_pairs(old, windows, MAX_PAIRS - len(pairs))[0])
            if len(pairs) >= MAX_PAIRS:
                return dict(result, state="prior")
            extra, limited, errors = callback_pairs(old, callbacks)
            result.update(limited=limited, errors=errors)
            if not extra:
                return dict(result, state="no_client")
            result.update(requests=[dict(basis=q.basis, tests=identify(q)) for q in pairs + extra])
            return dict(result, state="ready")
    except Unobserved as exc:
        return dict(result, state=str(exc))


def freeze():
    HOME.mkdir(exist_ok=False)
    with ThreadPoolExecutor(3) as pool:
        for row in pool.map(discover, population().items()):
            _append(PLAN, row)
    print(_digest(PLAN.read_text()), Counter(r["state"] for r in _read_jsonl(PLAN)))


def run(execute):
    if _digest(PLAN.read_text()) != REGISTERED:
        raise ValueError("different plan")
    data = _read_jsonl(PLAN)
    dest = HOME / "attempts"
    if execute:
        dest.mkdir(exist_ok=False)
    paths = set()
    results = []
    for (p, g), row in zip(population().items(), data, strict=True):
        if (
            row["key"] != _digest(p.head)
            or row["role"] != g
            or bool(row["requests"]) != (row["state"] == "ready")
        ):
            raise ValueError("unexpected membership")
        if not row["requests"]:
            continue
        if row != discover((p, g)) or len(row["requests"]) > MAX_PAIRS:
            raise ValueError("changed input")
        folder = dest / row["key"]
        paths.add(folder)
        if execute:
            folder.mkdir()
        ledger = Ledger(folder)
        task = "callbacks-" + REGISTERED[:16] + "-" + row["key"][:16]
        if execute:
            run_relation_shadow(
                location(g) / p.library / "repo",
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
            raise ValueError("unexpected run")
        observed = entry["observations"]
        if len(observed) != len(row["requests"]) and not entry.get("reason"):
            raise ValueError("missing disposition")
        for i, obs in enumerate(observed):
            ref = row["requests"][i]
            if ref["basis"] != obs["basis"] or ref["tests"] != obs["test_digests"]:
                raise ValueError("different probes")
            if obs["basis"] == "base_callback" and obs["calls"]:
                raise ValueError("unredacted client")
            if obs["outcome"] != "deferred" and (
                obs["runs"] != 12
                or not obs["context"]
                or not any(obs["executed_change"])
                or entry.get("executor_profile") != client.CONTAINER_PROFILE
            ):
                raise ValueError("incomplete execution")
        results.append(
            dict(
                key=row["key"],
                reason=entry.get("reason"),
                ledger=_digest(ledger.path.read_text()),
                observations=observed,
            )
        )
    if paths != set(dest.iterdir()):
        raise ValueError("missing or extra records")
    print(
        json.dumps(
            dict(
                plan=REGISTERED,
                population=len(data),
                states=Counter(r["state"] for r in data),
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
    action = parser.parse_args().action
    if action == "freeze":
        freeze()
    else:
        run(action == "run")
