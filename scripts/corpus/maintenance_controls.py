"""D-315 control candidates. Reapply the prior measurement to D-313 inputs."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import history_inputs as src
import maintenance_catalog as catalog
import source_controls as controls

HOME = catalog.HOME / "controls"
PLAN = HOME / "selected.jsonl"
OUT = HOME / "audit.jsonl"
REGISTERED = "d257ffcc2dfe6456c925c40d0a2dacea8f5f8f3e1fc3f8ab1e4eec5fe19acf58"


def selected():
    choices = [r for r in catalog.inventory() if r["status"] == "no_test" and r["prod"]]
    if len(choices) != 3183 or len({r["head"] for r in choices}) != 3183:
        raise ValueError("incomplete control source")
    return sorted(
        choices,
        key=lambda r: (r["lib"], hashlib.sha256(("E02-control|" + r["head"]).encode()).digest()),
    )


@contextmanager
def sampling():
    """Enter on the controller before starting workers and restore on exit."""
    old = src.BASE, controls.REGISTERED
    try:
        src.BASE, controls.REGISTERED = catalog.HOME, REGISTERED
        yield
    finally:
        src.BASE, controls.REGISTERED = old


def freeze():
    rows = selected()
    HOME.mkdir()
    with PLAN.open("x") as out:
        for row in rows:
            print(json.dumps(row, sort_keys=True), file=out)
    print(src.digest(PLAN), len(rows))


def records():
    if src.digest(PLAN) != REGISTERED:
        raise ValueError("unregistered control plan")
    rows = src.read(PLAN)
    if rows != selected():
        raise ValueError("control plan drift")
    return rows


def run():
    rows = records()
    with OUT.open("x") as out, sampling(), ThreadPoolExecutor(2) as pool:
        for i, r in enumerate(pool.map(controls.screen, rows), 1):
            print(json.dumps(r, sort_keys=True), file=out, flush=True)
            if i % 200 == 0:
                print(i, flush=True)


def collect(recheck=False):
    rows, data = records(), src.read(OUT)
    for r, d in zip(rows, data, strict=True):
        if d["plan"] != REGISTERED or any(d[k] != r[k] for k in ("lib", "head", "base")):
            raise ValueError("control result identity changed")
        if d["tip"] != (catalog.HOME / (r["lib"] + ".ref")).read_text().strip():
            raise ValueError("control tip drift")
    if recheck:
        with sampling(), ThreadPoolExecutor(2) as pool:
            if list(pool.map(controls.screen, rows)) != data:
                raise ValueError("control history drift")
    candidates = [d for d in data if d["state"] == "candidate"]
    keep = list(controls.retain(candidates))
    summary = dict(
        plan=REGISTERED,
        source=catalog.FROZEN,
        results=src.digest(OUT),
        rows=len(rows),
        projects=len({r["lib"] for r in rows}),
        order_digest=hashlib.sha256(json.dumps([r["head"] for r in keep]).encode()).hexdigest(),
        outcomes=Counter(r["state"] for r in data),
        candidate_projects=len({r["lib"] for r in candidates}),
        disjoint=len(keep),
        disjoint_projects=len({r["lib"] for r in keep}),
        adjudicated=0,
        precision=None,
        false_publication_rate=None,
    )
    return keep, summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "run", "audit", "recheck"))
    action = parser.parse_args().action
    if action == "freeze":
        freeze()
    elif action == "run":
        run()
    else:
        print(json.dumps(collect(action == "recheck")[1], indent=2, sort_keys=True))
