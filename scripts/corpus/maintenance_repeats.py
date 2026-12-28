"""E-02 historical qualification on the separate D-313 sample. No product input."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import history_extension as ext
import history_inputs as src
import history_oracles as h
import maintenance_catalog as catalog

HOME = catalog.HOME / "repeats"
PLAN = HOME / "plan.jsonl"
REGISTERED = "ddb7a35441b0d71711e8124de534c03d75584cf322a34a1912fa3e61ba74ef1a"


@contextmanager
def paths():
    """Use only within this standalone controller, outside the worker pool."""
    old = src.BASE, ext.HOME, ext.REGISTERED
    try:
        src.BASE, ext.HOME, ext.REGISTERED = catalog.HOME, HOME, REGISTERED
        yield
    finally:
        src.BASE, ext.HOME, ext.REGISTERED = old


def sample():
    rows = catalog.inventory()
    targets = sorted((r for r in rows if r["correction"]), key=lambda r: (r["lib"], r["head"]))
    if len(targets) != 801 or len({r["head"] for r in targets}) != 801:
        raise ValueError("correction inventory drift")
    return targets, src.check_history(rows)


def freeze():
    rows, _ = sample()
    HOME.mkdir()
    with paths(), ThreadPoolExecutor(3) as pool, PLAN.open("x") as stream:
        for row in pool.map(src.configure, rows):
            print(json.dumps(row, sort_keys=True), file=stream)
    print(src.digest(PLAN), src.summary(src.read(PLAN)))


def records():
    if src.digest(PLAN) != REGISTERED:
        raise ValueError("unregistered qualification plan")
    rows, history = sample()
    jobs = src.read(PLAN)
    for row, job in zip(rows, jobs, strict=True):
        if any(row[k] != job[k] for k in ("lib", "head", "base", "status", "correction")):
            raise ValueError("sample changed")
    return jobs, history


def run():
    jobs, history = records()
    if h.image_id(ext.TAG) != ext.IMAGE:
        raise ValueError("unregistered runtime")
    for name in ("discovery", "replication"):
        (HOME / name).mkdir()
    with paths():
        with ThreadPoolExecutor(3) as pool:
            results = pool.map(lambda j: ext.explore(j, history, True), jobs)
            keep = [
                (j, r) for j, (r, _) in zip(jobs, results, strict=True) if r["reason"] == "boundary"
            ]
        with ThreadPoolExecutor(2) as pool:
            confirmed = sum(pool.map(lambda pair: ext.repeat(*pair, True), keep))
    h.write(HOME / "completion.json", dict(plan=REGISTERED, initial=len(keep), confirmed=confirmed))


def collect():
    jobs, history = records()
    for name in ("discovery", "replication"):
        if not (HOME / name).is_dir():
            raise ValueError("missing observations")
    if {p.name for p in (HOME / "discovery").iterdir()} != {j["head"] for j in jobs}:
        raise ValueError("discovery membership changed")
    outcomes, exits = Counter(), Counter()
    initial, complete = set(), []
    with paths():
        for j in jobs:
            r, codes = ext.explore(j, history, False)
            outcomes[r["reason"]] += 1
            exits.update(codes)
            if r["reason"] == "boundary":
                initial.add(j["head"])
                if ext.repeat(j, r, False):
                    complete.append((j, r))
    if {p.name for p in (HOME / "replication").iterdir()} != initial:
        raise ValueError("confirmation membership changed")
    if h.load(HOME / "completion.json") != dict(
        plan=REGISTERED, initial=len(initial), confirmed=len(complete)
    ):
        raise ValueError("incomplete outcomes")
    repair_versions = {j[k] for j in jobs for k in ("base", "head")}
    unique = {r["head"] for _, r in complete}
    summary = dict(
        inventory=catalog.FROZEN,
        plan=REGISTERED,
        image=ext.IMAGE,
        selection=src.summary(jobs),
        discovery=outcomes,
        exits=exits,
        repeats=12 * len(initial),
        confirmed=len(complete),
        projects=len({j["lib"] for j, _ in complete}),
        unique_introductions=len(unique),
        introductions_also_sampled_as_repairs=len(unique & {j["head"] for j in jobs}),
        either_endpoint_in_repairs=sum(
            bool({r["head"], r["base"]} & repair_versions) for _, r in complete
        ),
        severity=None,
        major_recall=None,
        precision=None,
    )
    return jobs, complete, summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "run", "audit"))
    action = parser.parse_args().action
    if action == "freeze":
        freeze()
    elif action == "run":
        run()
    else:
        print(json.dumps(collect()[2], indent=2, sort_keys=True))
