"""Verify D-292 client-pair plans, preserving old decisions and all abstentions."""

import json
import re
import sys
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from client_score import check_bundle_inventory, index_trials, verify_trial
from container_pairing import _append, _digest, _git, _read_jsonl
from usage_audit import CORPUS, client, location, population

from attest.review.client_pairs import from_clients
from attest.review.probe import probe_test_body
from attest.review.relation_shadow import MAX_PAIRS, Unobserved, _Experiment, _plan, _revision

HOME = CORPUS / "client-pairs"


def source_group():
    repo = Path(".attest/corpora/attest").resolve()
    tip = "6094a2cfba028299a86b550281b5b669ec05c63e"
    out = {}
    for line in _git(
        repo, "log", tip, "--first-parent", "--merges", "--format=%H %P %s"
    ).splitlines():
        head, base, _, subject = line.split(" ", 3)
        if re.match(r"Merge pull request #([0-9]+)", subject):
            out[client.Pair("attest", base, head)] = "self"
    assert len(out) == 76
    return out


def repository(p, g):
    return (
        Path(".attest/corpora/attest").resolve()
        if g == "self"
        else location(g) / p.library / "repo"
    )


def plan(p, g):
    repo = repository(p, g)
    win = []
    earlier, n, skipped = _plan(repo, p.base, p.head, clients=win)
    status = "no_open_slot" if len(earlier) >= MAX_PAIRS else "no_window"
    pairs = []
    clipped = False
    unreadable = 0
    if len(earlier) < MAX_PAIRS and win:
        try:
            with _revision(repo, p.base) as old:
                pairs, clipped, unreadable = from_clients(old, win, earlier)
            status = "read"
        except Unobserved as exc:
            status = str(exc)
    selected = pairs[: max(MAX_PAIRS - len(earlier), 0)]
    jobs = []
    for i, pair in enumerate(selected):
        assert pair.basis == "base_client"
        jobs.append(
            dict(
                pair=asdict(p),
                change=asdict(client.Change(pair.path, pair.changed[0], (pair.symbol,))),
                unit=f"{p.head}-{i}",
                diff=_digest(p.diff(repo=repo)),
                calls=[asdict(client.Call(pair.probe(1), "default", ("base_client",)))],
                digests=[_digest(probe_test_body(pair.probe(k))) for k in (0, 1)],
            )
        )
    return dict(
        pair=asdict(p),
        prior=len(earlier),
        prior_digests=[
            _digest(probe_test_body(pair.probe(k))) for pair in earlier[:MAX_PAIRS] for k in (0, 1)
        ],
        files=n,
        skipped=skipped,
        clipped=clipped,
        unreadable=unreadable,
        status=status,
        possible=len(pairs),
        jobs=jobs,
    ), selected


def freeze():
    HOME.mkdir()
    for p, g in {**population(), **source_group()}.items():
        row, _ = plan(p, g)
        _append(HOME / "plan.jsonl", row)
        print(p.library, row["status"], len(row["jobs"]), flush=True)
    print(_digest((HOME / "plan.jsonl").read_text()))


def frozen(digest):
    if (
        not __debug__
        or digest != "e73280d5310f77d49de77b32a148c814a7b53c9931fa9984c2e923d93ecd9a2f"
    ):
        raise ValueError("use the original plan and enabled checks")
    f = HOME / "plan.jsonl"
    data = _read_jsonl(f)
    groups = {**population(), **source_group()}
    assert (
        len(groups) == 232
        and [asdict(p) for p in groups] == [r["pair"] for r in data]
        and _digest(f.read_text()) == digest
    )
    return zip(data, groups.items(), strict=True)


def run(digest):
    (HOME / "trials").mkdir()
    for row, (p, g) in frozen(digest):
        if not row["jobs"] or g == "self":
            continue
        r, pairs = plan(p, g)
        assert json.loads(json.dumps(r)) == row
        repo = repository(p, g)
        with _revision(repo, p.base) as old, _revision(repo, p.head) as new:
            head = client.select_backend(new, production=True, remaining_s=240)
            base = client.select_backend(old, production=True, remaining_s=240)
            for job, pair in zip(row["jobs"], pairs, strict=True):
                root = HOME / "trials" / job["unit"]
                (root / p.library).mkdir(parents=True)
                if head.adapter is not None:
                    exp = _Experiment(
                        repo,
                        "usage-" + job["unit"],
                        head.adapter,
                        client.LIMITS,
                        time.monotonic() + 600,
                        time.monotonic,
                    )
                    obs = exp.measure(pair, ((p.base, old), (p.head, new)))
                else:
                    obs = {"outcome": "deferred", "reason": "backend_unavailable", "runs": 0}
                _append(root / "signals.jsonl", obs)
                if base.adapter is not None:
                    t = client.execute(root, digest, job, 0, base, repo)
                else:
                    t = dict(
                        unit=job["unit"],
                        index=0,
                        certification="backend_unavailable",
                        bundle="",
                        receipt="",
                        plan=digest,
                    )
                _append(root / "trials.jsonl", t)
                print(p.library, obs["outcome"], t["certification"], flush=True)


def audit(digest):
    expected = set()
    cases = []
    for row, (p, g) in frozen(digest):
        details = []
        for job in row["jobs"] if g != "self" else []:
            root = HOME / "trials" / job["unit"]
            expected.add(root)
            (obs,) = _read_jsonl(root / "signals.jsonl")
            if obs.get("reason") != "backend_unavailable":
                assert (
                    obs["test_digests"] == job["digests"]
                    and obs["calls"] == []
                    and obs["basis"] == "base_client"
                )
            if obs["outcome"] not in {"deferred", "lost_agreement", "agreement"}:
                raise ValueError("unexpected private outcome")
            if obs["outcome"] != "deferred" and (
                obs["runs"] != 12
                or obs["base"] != ["value", "value"]
                or not any(obs["executed_change"])
            ):
                raise ValueError("incomplete comparison")
            trials = _read_jsonl(root / "trials.jsonl")
            index_trials([job], trials, digest)
            check_bundle_inventory(root, trials)
            t = trials[0]
            if t["certification"] == "accepted":
                verify_trial(root, p, job, t, job["change"])
            details.append(
                dict(
                    shadow=obs["outcome"],
                    reason=obs.get("reason"),
                    runs=obs["runs"],
                    offline=t["certification"],
                    sealed=t["receipt"],
                )
            )
        cases.append(
            dict(
                role=g,
                key=_digest(p.library + p.head),
                prior=row["prior"],
                status=row["status"],
                eligible=row["possible"],
                selected=len(row["jobs"]),
                details=details,
            )
        )
    assert expected and expected == set((HOME / "trials").iterdir())
    result = {}
    for g in sorted({r["role"] for r in cases}):
        c = [x for x in cases if x["role"] == g]
        d = [t for x in c for t in x["details"]]
        result[g] = dict(
            edges=len(c),
            old=sum(x["prior"] > 0 for x in c),
            added=sum(x["selected"] > 0 and x["prior"] == 0 for x in c),
            new=sum(x["prior"] + x["selected"] > 0 for x in c),
            extra=sum(x["selected"] for x in c),
            shadow=Counter(t["shadow"] for t in d),
            offline=Counter(t["offline"] for t in d),
            runs=sum(t["runs"] for t in d),
        )
    return dict(plan=digest, totals=result, cases=cases)


if __name__ == "__main__":
    if sys.argv[1] == "freeze":
        freeze()
    if sys.argv[1] == "run":
        run(sys.argv[2])
    if sys.argv[1] == "audit":
        print(json.dumps(audit(sys.argv[2]), sort_keys=True, indent=2))
