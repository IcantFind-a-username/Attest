"""D-296: pre-register and audit only the new client-slice attempts."""

from __future__ import annotations

import argparse
import json
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

import client_slices
import joint_policy as j
from client_score import check_bundle_inventory, index_trials, verify_trial
from container_pairing import _append, _digest, _git, _read_jsonl
from forward_replay import changes
from runtime_contract_shadow import archive
from usage_audit import client

HOME = j.CORPUS / "client-slices"
PLAN = HOME / "plan.jsonl"
TRIALS = HOME / "trials"
REGISTERED = "ed0524c12a18579b2c0a619670abd7414aa338729584fb75a9184ad136b2f7ac"


def recipe(job):
    return job["change"]["path"], json.dumps(job["calls"][0]["spec"], sort_keys=True)


def prepare(pair, repo, previous):
    record = dict(
        pair=asdict(pair), jobs=[], runtime={"status": "empty"}, had_calls=bool(previous["jobs"])
    )
    seen = {recipe(job) for job in previous["jobs"]}
    if repo.resolve() != repo or _git(repo, "rev-parse", pair.head + "^").strip() != pair.base:
        raise ValueError("unexpected repository or parent")
    with tempfile.TemporaryDirectory() as d:
        tree = Path(d).resolve() / "base"
        try:
            archive(repo, pair.base, tree)
        except ValueError:
            record["runtime"]["status"] = "archive_refusal"
            return record
        targets = [
            client_slices.u.Target(c.path, c.line, c.symbols) for c in changes(repo, pair, tree)
        ]
        discovery = client_slices.discover(tree, targets)
        record.update(unreadable=discovery.unreadable, clipped=discovery.clipped)
        delta = _digest(pair.diff(repo=repo))
        for proposal in discovery.calls:
            job = dict(
                pair=asdict(pair),
                diff=delta,
                change=asdict(proposal.target),
                calls=[asdict(client.Call(proposal.spec, "default", (proposal.source,)))],
                unit=pair.head + "-s" + str(len(record["jobs"])),
            )
            if recipe(job) in seen:
                continue
            if len(record["jobs"]) == 4:
                record["clipped"] = True
                break
            record["jobs"].append(job)
            seen.add(recipe(job))
        if record["jobs"]:
            record["runtime"] = j.runtime(tree)
    return record


def source(p, group):
    return j.traces.location(j.source(group)) / p.library / "repo"


def freeze():
    HOME.mkdir(exist_ok=False)
    for (pair, group), old in zip(j.cohort().items(), j.read(j.FROZEN_PLAN), strict=True):
        row = prepare(pair, source(pair, group), old)
        _append(PLAN, row)
        print(pair.library, row["runtime"]["status"], len(row["jobs"]), flush=True)
    print(_digest(PLAN.read_text()))


def read():
    raw = PLAN.read_text()
    if _digest(raw) != REGISTERED:
        raise ValueError("unknown plan")
    rows = [json.loads(x) for x in raw.splitlines()]
    unique = set()
    for p, r, old in zip(j.cohort(), rows, j.read(j.FROZEN_PLAN), strict=True):
        if r["pair"] != asdict(p) or len(r["jobs"]) > 4 or r["had_calls"] != bool(old["jobs"]):
            raise ValueError("changed cohort")
        existing = {recipe(k) for k in old["jobs"]}
        for i, job in enumerate(r["jobs"]):
            if (
                job["pair"] != r["pair"]
                or len(job["calls"]) != 1
                or recipe(job) in existing
                or job["unit"] in unique
                or job["unit"] != f"{p.head}-s{i}"
            ):
                raise ValueError("repeated or reassigned trial")
            unique.add(job["unit"])
            existing.add(recipe(job))
    return rows


def run():
    groups = j.cohort()
    rows = read()
    TRIALS.mkdir(exist_ok=False)

    def library(name):
        for p, r in zip(groups, rows, strict=True):
            if p.library != name or not r["jobs"]:
                continue
            repo = source(p, groups[p])
            if repo.resolve() != repo or _git(repo, "rev-parse", p.head + "^").strip() != p.base:
                raise ValueError("changed repository")
            diff = _digest(p.diff(repo=repo))
            image = r["runtime"].get("image")
            if image:
                ref = client.ContainerImage(image, image)
                backend = client.BackendSelection(
                    client.ContainerAdapter(ref), client.CONTAINER_PROFILE, "slices", ref
                )
            for job in r["jobs"]:
                if diff != job["diff"]:
                    raise ValueError("changed patch")
                root = TRIALS / job["unit"]
                (root / name).mkdir(parents=True, exist_ok=False)
                if image:
                    t = client.execute(root, REGISTERED, job, 0, backend, repo)
                else:
                    t = dict(
                        index=0,
                        plan=REGISTERED,
                        unit=job["unit"],
                        certification="backend_unavailable",
                        receipt="",
                        bundle="",
                    )
                _append(root / "trials.jsonl", t)
                print(name, t["certification"], flush=True)
                if t["certification"] == "accepted":
                    verify_trial(root, p, job, t, job["change"])

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(library, sorted({p.library for p in groups})))


def audit():
    groups = j.cohort()
    rows = read()
    if set(TRIALS.iterdir()) != {TRIALS / job["unit"] for r in rows for job in r["jobs"]}:
        raise ValueError("trial inventory")
    output = []
    for p, r in zip(groups, rows, strict=True):
        outcomes = []
        for job in r["jobs"]:
            root = TRIALS / job["unit"]
            data = _read_jsonl(root / "trials.jsonl")
            index_trials([job], data, REGISTERED)
            check_bundle_inventory(root, data)
            (t,) = data
            if t.get("image") != r["runtime"].get("image") or bool(t.get("image")) == (
                t["certification"] == "backend_unavailable"
            ):
                raise ValueError("different runtime")
            if t["certification"] == "accepted":
                verify_trial(root, p, job, t, job["change"])
            outcomes.append(
                dict(
                    status=j.reason(t),
                    basis=job["calls"][0]["sources"][0],
                    sealed=t["receipt"],
                    elapsed=t.get("seconds"),
                    base=t.get("base", []),
                    head=t.get("head", []),
                )
            )
        output.append(
            dict(
                key=_digest(p.head),
                library=p.library,
                role=groups[p],
                had_calls=r["had_calls"],
                runtime=r["runtime"],
                clipped=r.get("clipped"),
                unreadable=r.get("unreadable"),
                results=outcomes,
            )
        )
    totals = {}
    for role in sorted(set(groups.values())):
        sample = [o for o in output if o["role"] == role]
        attempts = [x for o in sample for x in o["results"]]
        totals[role] = dict(
            edges=len(sample),
            planned=sum(bool(o["results"]) for o in sample),
            new_edges=sum(not o["had_calls"] and bool(o["results"]) for o in sample),
            calls=len(attempts),
            reasons=Counter(t["status"] for t in attempts),
            runtime=Counter(o["runtime"]["status"] for o in sample),
            accepted_edges=sum(any(t["sealed"] for t in o["results"]) for o in sample),
        )
    print(
        json.dumps(
            dict(plan=REGISTERED, totals=totals, edges=output, major_recall=None, precision=None),
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["freeze", "run", "audit"])
    {"freeze": freeze, "run": run, "audit": audit}[parser.parse_args().action]()
