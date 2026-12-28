"""Project-private feasibility census for pairing natural history controls."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import history_inputs as src
import qualify_controls

HOME = src.BASE / "control-candidates"
PLAN = HOME / "selected.jsonl"
OUT = HOME / "audit.jsonl"
REGISTERED = "024a820c4031b25f69ef7079c082476d7c9657d9819be1197f0cc8b29f9776dd"
AS_OF = datetime(2026, 12, 27, 16, tzinfo=UTC)


def selected():
    rows = src.inventory()
    cases = [x for x in rows if x["status"] == "no_test" and x["prod"]]
    if len(cases) != 2271 or len({x["head"] for x in cases}) != len(cases):
        raise ValueError("source census drift")
    return sorted(
        cases,
        key=lambda x: (x["lib"], hashlib.sha256(("E02-control|" + x["head"]).encode()).digest()),
    )


def freeze():
    rows = selected()
    HOME.mkdir(exist_ok=False)
    with PLAN.open("x") as f:
        for row in rows:
            print(json.dumps(row, sort_keys=True), file=f)
    print(src.digest(PLAN), len(rows), len({r["lib"] for r in rows}))


def screen(row):
    name, head = row["lib"], row["head"]
    repo = src.BASE / name
    tip = (src.BASE / (name + ".ref")).read_text().strip()
    parents = src.git(repo, "rev-list", "--parents", "-1", head).decode().split()
    if parents[:2] != [head, row["base"]]:
        raise ValueError("parent mismatch")

    def result(state):
        return dict(head=head, base=row["base"], lib=name, tip=tip, state=state, plan=REGISTERED)

    if len(parents) != 2:
        return result("merge")
    try:
        review = qualify_controls.qualify(repo, head, as_of=AS_OF, tip=tip, early_stop=True)
    except (ValueError, OSError, RuntimeError):
        return result("unavailable")
    if review.error:
        return result("unavailable")
    if not review.age_ok:
        return result("age")
    if not review.files:
        return result("no_addition")
    if not review.qualifies:
        return result("changed_after")
    if review.truncated or any(f.added != f.surviving or f.reason for f in review.files):
        raise ValueError("unexpected partial or touched control")
    if not any(f.path in row["prod"] and f.surviving > 0 for f in review.files):
        return result("no_module_addition")
    return {**result("candidate"), "added": review.added, "files": len(review.files)}


def records():
    if src.digest(PLAN) != REGISTERED:
        raise ValueError("unknown control cohort")
    rows = src.read(PLAN)
    if rows != selected():
        raise ValueError("membership drift")
    return rows


def run():
    rows = records()
    with OUT.open("x") as f, ThreadPoolExecutor(2) as pool:
        for i, row in enumerate(pool.map(screen, rows), 1):
            print(json.dumps(row, sort_keys=True), file=f, flush=True)
            if i % 200 == 0:
                print(i, flush=True)


def retain(candidates):
    seen = set()
    for r in candidates:
        if r["head"] in seen or r["base"] in seen:
            continue
        seen.update((r["base"], r["head"]))
        yield r


def audit(check):
    rows = records()
    data = src.read(OUT)
    for src_row, result in zip(rows, data, strict=True):
        if result["plan"] != REGISTERED or any(
            src_row[k] != result[k] for k in ("base", "head", "lib")
        ):
            raise ValueError("lost control evidence")
    if check:
        with ThreadPoolExecutor(2) as pool:
            if list(pool.map(screen, rows)) != data:
                raise ValueError("control drift")
    cold = [r for r in data if r["state"] == "candidate"]
    eligible = list(retain(cold))
    keep = [r["head"] for r in eligible]
    print(
        json.dumps(
            dict(
                plan=REGISTERED,
                results=src.digest(OUT),
                source=src.INVENTORY,
                order_digest=hashlib.sha256(json.dumps(keep).encode()).hexdigest(),
                rows=len(rows),
                projects=len({r["lib"] for r in rows}),
                outcomes=Counter(r["state"] for r in data),
                candidate_projects=len({r["lib"] for r in cold}),
                disjoint=len(eligible),
                disjoint_projects=len({r["lib"] for r in eligible}),
                adjudicated=0,
                precision=None,
                false_publication_rate=None,
            ),
            sort_keys=True,
            indent=2,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "run", "audit", "recheck"))
    arg = parser.parse_args().action
    if arg == "freeze":
        freeze()
    elif arg == "run":
        run()
    else:
        audit(arg == "recheck")
