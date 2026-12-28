"""Count every compatibility candidate and privately replay only new pairs."""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import asdict

import call_audit
import client_pair_audit
from container_pairing import _append, _digest, _read_jsonl
from usage_audit import CORPUS, client

from attest.review.client_pairs import from_clients
from attest.review.position_pairs import _moved, position_pairs
from attest.review.probe import probe_test_body
from attest.review.relation_shadow import MAX_PAIRS, Unobserved, _Experiment, _plan, _revision

ROOT = CORPUS / "position-pairs"
PLAN = ROOT / "requests.jsonl"
REGISTERED = "447a7ab984165544560b8b853ed66c52b1b1a83c608c04a4cc535b6bf66549ad"


def cases():
    rows = call_audit.cases()
    for p, g in client_pair_audit.source_group().items():
        rows.append(dict(**asdict(p), group=g, quarantined=False))
    if len(rows) != 2012 or len({r["head"] for r in rows}) != 2012:
        raise ValueError("wrong population")
    return rows


def inputs(c):
    if c["quarantined"]:
        return None, None, "reserved"
    if c["group"] == "self":
        p = client.Pair(c["library"], c["base"], c["head"])
        return p, client_pair_audit.repository(p, "self"), None
    if c["library"] == "itsdangerous":
        return None, None, "scope"
    p, repo = call_audit.source(c)
    names = call_audit._git(repo, "diff", "--name-only", p.base, p.head).splitlines()
    if any(call_audit.OUTSIDE.search(f) for f in names):
        return None, None, "scope"
    return p, repo, None


def identify(pair):
    return [_digest(probe_test_body(pair.probe(k))) for k in (0, 1)]


def plan(c):
    data = dict(key=_digest(c["head"]), role=c["group"], requested=[], prior=[])

    def done(status, pairs=()):
        data["requested"] = [identify(p) for p in pairs]
        return {**data, "status": status}, pairs

    p, repo, refusal = inputs(c)
    if refusal:
        return done(refusal)
    windows = []
    try:
        earlier, n, skipped = _plan(repo, p.base, p.head, clients=windows)
        data.update(files=n, skipped=skipped)
        if not any(_moved(w) for w in windows):
            return done("no_shift")
        if len(earlier) >= MAX_PAIRS:
            return done("full")
        with _revision(repo, p.base) as old:
            clients, _, _ = from_clients(old, windows, earlier)
            prior = (earlier + clients)[:MAX_PAIRS]
            data["prior"] = [identify(q) for q in prior]
            if len(prior) >= MAX_PAIRS:
                return done("full")
            more, clipped, errors = position_pairs(old, windows, MAX_PAIRS - len(prior))
            data.update(clipped=clipped, errors=errors)
            return done("proposed" if more else "no_example", more)
    except Unobserved as exc:
        return done(str(exc))


def freeze():
    ROOT.mkdir(exist_ok=False)
    groups = cases()

    def each(name):
        return {c["head"]: plan(c)[0] for c in groups if c["library"] == name}

    with ThreadPoolExecutor(4) as pool:
        keyed = {
            k: v
            for group in pool.map(each, sorted({c["library"] for c in groups}))
            for k, v in group.items()
        }
    for c in groups:
        _append(PLAN, keyed[c["head"]])
    print(_digest(PLAN.read_text()), Counter(x["status"] for x in keyed.values()))


def measure(execute):
    if _digest(PLAN.read_text()) != REGISTERED:
        raise ValueError("plan drift")
    target = ROOT / "response"
    if execute:
        target.mkdir(exist_ok=False)
    disposition = Counter()
    counts = {}
    results = []
    paths = set()
    for c, row in zip(cases(), _read_jsonl(PLAN), strict=True):
        if row["role"] != c["group"] or row["key"] != _digest(c["head"]):
            raise ValueError("changed population")
        counts.setdefault(c["group"], Counter())[row["status"]] += 1
        if not row["requested"]:
            continue
        repeated, pairs = plan(c)
        if row != repeated or len(row["prior"]) + len(pairs) > MAX_PAIRS:
            raise ValueError("client or slot drift")
        with ExitStack() as stack:
            if execute:
                p, repo, _ = inputs(c)
                old, new = [stack.enter_context(_revision(repo, sha)) for sha in (p.base, p.head)]
                backend = client.select_backend(new, production=True, remaining_s=240)
            for i, pair in enumerate(pairs):
                path = target / (row["key"] + f"-{i}.jsonl")
                paths.add(path)
                if execute:
                    if backend.adapter and backend.profile == client.CONTAINER_PROFILE:
                        exp = _Experiment(
                            repo,
                            "position-" + p.head[:12],
                            backend.adapter,
                            client.LIMITS,
                            time.monotonic() + 300,
                            time.monotonic,
                        )
                        obs = exp.measure(pair, ((p.base, old), (p.head, new)))
                    else:
                        obs = dict(outcome="deferred", reason="backend_unavailable", runs=0)
                    _append(path, dict(plan=REGISTERED, observation=obs))
                (entry,) = _read_jsonl(path)
                obs = entry["observation"]
                if (
                    entry["plan"] != REGISTERED
                    or obs.get("calls")
                    or (obs.get("test_digests") and obs["test_digests"] != identify(pair))
                ):
                    raise ValueError("private evidence mismatch")
                if obs["outcome"] != "deferred" and (
                    obs["runs"] != 12 or not obs.get("context") or not any(obs["executed_change"])
                ):
                    raise ValueError("incomplete observation")
                disposition[obs["outcome"]] += 1
                results.append(
                    dict(
                        key=row["key"],
                        role=c["group"],
                        outcome=obs["outcome"],
                        runs=obs["runs"],
                        tests=identify(pair),
                        reason=obs.get("reason"),
                        digest=_digest(path.read_text()),
                    )
                )
    if set(target.iterdir()) != paths:
        raise ValueError("unexpected files")
    print(
        json.dumps(
            dict(
                plan=REGISTERED,
                cohort=counts,
                private_outcomes=disposition,
                observations=results,
                precision=None,
                major_recall=None,
            ),
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["freeze", "run", "audit"])
    action = parser.parse_args().action
    if action == "freeze":
        freeze()
    else:
        measure(action == "run")
