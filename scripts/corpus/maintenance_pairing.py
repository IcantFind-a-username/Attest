"""E-02 disjoint version screening with a stricter exclusion on both introduction endpoints."""

from __future__ import annotations

import argparse
import json
from collections import Counter

import history_inputs as src
import history_oracles as h
import history_pairing as prior
import maintenance_catalog as catalog
import maintenance_controls as controls
import maintenance_repeats as repeats

OUT = catalog.HOME / "paired-ledger.json"
OLD = "a765e34d68b891fe8fc991a503e805a0d0cb6d9ae992617338487d18fe1f2204"
SCREEN = "79a7c43f44dab41f9bc871759ae05f502f5cd3305646d498bf24b64cccfc8012"


def combine(boundaries, candidates, previous, repairs):
    blocked = set(repairs)
    excluded = []
    pool = []
    for r in boundaries:
        versions = prior.versions(r)
        blocked.update(versions)
        if len(versions) != 4:
            excluded.append(dict(r, state="reused_endpoint"))
        elif prior.endpoints(r) & repairs:
            excluded.append(dict(r, state="repair_overlap"))
        else:
            pool.append(r)
    ledger = prior.pair(pool, candidates, previous, set(), blocked)
    ledger["boundaries"].extend(excluded)
    return ledger


def verify(data):
    chosen = [r for r in data["boundaries"] if r["state"] == "paired"]
    matched = [c for c in data["controls"] if c["state"] == "paired"]
    by_head = {c["head"]: c for c in matched}
    if not len(by_head) == len(chosen) == len(matched):
        raise ValueError("unmatched candidate")
    seen = set()
    for r in chosen:
        c = by_head.pop(r["control"], None)
        if not c or c["lib"] != r["lib"]:
            raise ValueError("wrong pairing")
        versions = prior.versions(r) | prior.endpoints(c)
        if len(versions) != 6 or seen & versions:
            raise ValueError("repeated state")
        seen.update(versions)
    return len(chosen), {r["lib"] for r in chosen}


def gather():
    if src.digest(prior.OUT) != OLD or src.digest(controls.OUT) != SCREEN:
        raise ValueError("prior pair or current control digest drift")
    previous, digest = prior.exposure()
    if digest != prior.PREVIOUS:
        raise ValueError("earlier observation drift")
    earlier = src.inventory()
    for r in earlier:
        previous.update(prior.endpoints(r))
    previous.discard("")
    if {r["lib"] for r in earlier} & {r["lib"] for r in catalog.inventory()}:
        raise ValueError("overlapping projects")
    jobs, complete, summary = repeats.collect()
    pool, screen = controls.collect()
    if len(pool) != screen["disjoint"] or len(complete) != summary["confirmed"]:
        raise ValueError("review inputs changed")
    repairs = {j[k] for j in jobs for k in ("base", "head")}
    rows = [
        dict(lib=j["lib"], base=r["base"], head=r["head"], parent=j["base"], fix=j["head"])
        for j, r in complete
    ]
    data = combine(rows, pool, previous, repairs)
    if len(data["boundaries"]) != len(rows) or len(data["controls"]) != len(pool):
        raise ValueError("unaccounted endpoint")
    return data


def audit(create):
    data = gather()
    n, projects = verify(data)
    old = h.load(prior.OUT)
    old_pairs = [r for r in old["boundaries"] if r["state"] == "paired"]
    old_projects = {r["lib"] for r in old_pairs}
    if old_projects & projects:
        raise ValueError("repeated project")
    if create:
        h.write(OUT, data)
    if h.load(OUT) != data:
        raise ValueError("changed matching")
    sizes = Counter(r["lib"] for r in data["boundaries"] if r["state"] == "paired")
    print(
        json.dumps(
            dict(
                previous=OLD,
                controls=SCREEN,
                plan=repeats.REGISTERED,
                inventory=catalog.FROZEN,
                ledger=src.digest(OUT),
                introductions=Counter(r["state"] for r in data["boundaries"]),
                control_states=Counter(r["state"] for r in data["controls"]),
                pairs=n,
                projects=len(projects),
                project_sizes=sorted(sizes.values(), reverse=True),
                combined_candidate_pairs=n + len(old_pairs),
                combined_projects=len(projects | old_projects),
                adjudicated=0,
                precision=None,
                major_recall=None,
            ),
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "audit"))
    audit(parser.parse_args().action == "run")
