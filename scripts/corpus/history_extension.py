"""Untouched remainder of the D-297 source list with fixed supplementary dependencies."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import history_inputs as src
import history_oracles as h
from forward_oracles import archive, observe, provision_scm_version_file, same_node
from history_oracles import eligible, load, search, write

HOME = src.BASE / "remainder"
PLAN = HOME / "plan.jsonl"
IMAGE = "sha256:95f5503d345b561c259b4861c327a861a8113f26654e5b6a34347eb8c3478aa6"
TAG = "attest-history-6da379fe5b13ddfe:1"
REGISTERED = "7127dd1b6c125a0e00bee3ca5c434a47a0ebdf8b8f9700d1f64a46c0a5066c74"


def remainder():
    pilot, history = h.read_plan()
    active = {c["head"] for c in pilot}
    rows = sorted(
        (
            r
            for group in history.values()
            for r in group
            if r["status"] == "paired" and r["head"] not in active
        ),
        key=lambda r: (r["lib"], r["head"]),
    )
    if len(set(r["head"] for r in rows)) != 2090 or len(rows) != 2090 or len(active) != 299:
        raise ValueError("incomplete source cohort")
    return rows, history


def freeze():
    rows, _ = remainder()
    HOME.mkdir(exist_ok=False)
    with ThreadPoolExecutor(4) as pool, PLAN.open("x") as f:
        for i, row in enumerate(pool.map(src.configure, rows), 1):
            print(json.dumps(row, sort_keys=True), file=f, flush=True)
            if not i % 250:
                print(i, flush=True)
    print(src.summary(src.read(PLAN)), src.digest(PLAN))


def execute(job, rev, targets, log):
    repo = src.BASE / job["lib"]
    try:
        with tempfile.TemporaryDirectory() as d:
            tree = Path(d).resolve() / "tree"
            archive(repo, rev, tree, timeout=60)
            for name, expected in job["files"].items():
                data = src.git(repo, "show", job["head"] + ":" + name)
                target = tree / name
                if hashlib.sha256(data).hexdigest() != expected:
                    raise ValueError("test drift")
                if (
                    target.resolve() != target
                    or target.is_symlink()
                    or not target.is_relative_to(tree)
                ):
                    return {"revision": rev, "unavailable": "indirect_path"}
                target.parent.mkdir(exist_ok=True, parents=True)
                target.write_bytes(data)
            provision_scm_version_file(tree)
            result = observe(tree, job["lib"], targets, IMAGE, log, "project")
            if not isinstance(result.get("rows", {}), dict) or not all(
                isinstance(row, dict) for row in result.get("rows", {}).values()
            ):
                return {"revision": rev, "unavailable": "format"}
            return {**result, "revision": rev, "image": IMAGE}
    except (
        ValueError,
        OSError,
        RuntimeError,
        subprocess.SubprocessError,
        TypeError,
        RecursionError,
    ) as error:
        return {"revision": rev, "unavailable": type(error).__name__}


def explore(job, history, execute_now):
    root = HOME / "discovery" / job["head"]
    if execute_now:
        root.mkdir()
    data = {}

    def record(revision):
        if revision not in data:
            result = root / (revision + ".json")
            if execute_now:
                write(result, execute(job, revision, job["selected"], result.with_suffix(".log")))
            d = load(result)
            if d.get("revision") != revision or (
                "unavailable" not in d and d.get("image") != IMAGE
            ):
                raise ValueError("incorrect revision")
            data[revision] = d
        return data[revision]

    report = search(job, history, record)
    report.update(runs=len(data), repair=job["head"], image=IMAGE, plan=REGISTERED)
    p = root / "report.json"
    if execute_now:
        write(p, report)
        print(report["reason"], report["runs"], flush=True)
    if load(p) != report or {x.stem for x in root.glob("*.json")} != set(data) | {"report"}:
        raise ValueError("discovery record drift")
    return report, Counter(str(v.get("exit", "refused")) for v in data.values())


def repeat(job, report, execute_now):
    folder = HOME / "replication" / job["head"]
    node = report["node"]
    if not eligible(node, job):
        raise ValueError("selector drift")
    repo = src.BASE / job["lib"]
    states = dict(base=report["base"], head=report["head"], parent=job["base"], fix=job["head"])
    for left, right in (("base", "head"), ("parent", "fix")):
        if src.git(repo, "rev-parse", states[right] + "^").decode().strip() != states[left]:
            raise ValueError("invalid boundary")
    if execute_now:
        folder.mkdir()
    verdicts = []
    paths = set()
    for i in range(3):
        trace = {}
        for label, revision in states.items():
            result = folder / f"{i}-{label}.json"
            paths.add(result)
            if execute_now:
                write(result, execute(job, revision, [node], result.with_suffix(".log")))
            current = load(result)
            if current.get("revision") != revision or (
                "unavailable" not in current and current.get("image") != IMAGE
            ):
                raise ValueError("wrong followup revision")
            trace[label] = current
        verdicts.append(
            same_node(trace, node)
            and all(
                r.get("local") is True and set(r.get("rows", {})) == {node} for r in trace.values()
            )
        )
    if set(folder.glob("*.json")) != paths:
        raise ValueError("wrong followup inventory")
    if execute_now:
        print("confirmed" if all(verdicts) else "inconsistent", flush=True)
    return all(verdicts)


def read_plan():
    if src.digest(PLAN) != REGISTERED:
        raise ValueError("unknown remainder plan")
    cases, history = remainder()
    jobs = src.read(PLAN)
    for case, job in zip(cases, jobs, strict=True):
        if any(job[k] != case[k] for k in ("base", "head", "lib", "status")):
            raise ValueError("wrong sample")
    return jobs, history


def run(index):
    jobs, history = read_plan()
    if index not in range(4) or h.image_id(TAG) != IMAGE:
        raise ValueError("wrong partition or image")
    for key in ("discovery", "replication"):
        (HOME / key).mkdir(exist_ok=True)
    group = jobs[index::4]
    keep = []
    with ThreadPoolExecutor(3) as pool:
        for job, (report, _) in zip(
            group, pool.map(lambda item: explore(item, history, True), group), strict=True
        ):
            if report["reason"] == "boundary":
                keep.append((job, report))
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda p: repeat(*p, True), keep))
    write(
        HOME / f"partition-{index}.json",
        dict(
            index=index,
            total=len(group),
            boundaries=len(keep),
            confirmed=sum(results),
            plan=REGISTERED,
            image=IMAGE,
        ),
    )


def audit():
    jobs, history = read_plan()
    pilot, _ = h.read_plan()
    pilot_heads = {x["head"] for x in pilot}
    pilot_versions = set()
    for j in pilot:
        prior = h.EXPERIMENT / j["head"]
        pilot_versions.update(x.stem for x in prior.glob("*.json") if x.stem != "report")
        pilot_versions.update((j["head"], j["base"]))
    if set((HOME / "discovery").iterdir()) != {HOME / "discovery" / x["head"] for x in jobs}:
        raise ValueError("missing or extra cases")
    complete = []
    outcomes = Counter()
    exits = Counter()
    keep = []
    for i in range(4):
        group = jobs[i::4]
        initial = valid = 0
        for job in group:
            row, codes = explore(job, history, False)
            outcomes[row["reason"]] += 1
            exits.update(codes)
            if row["reason"] != "boundary":
                continue
            keep.append(job)
            initial += 1
            if repeat(job, row, False):
                complete.append((job, row))
                valid += 1
        expected = dict(
            index=i,
            total=len(group),
            boundaries=initial,
            confirmed=valid,
            plan=REGISTERED,
            image=IMAGE,
        )
        if load(HOME / f"partition-{i}.json") != expected:
            raise ValueError("partition mismatch")
    if set((HOME / "replication").iterdir()) != {HOME / "replication" / x["head"] for x in keep}:
        raise ValueError("incorrect confirmation inventory")
    all_heads = pilot_heads | {x["head"] for x in jobs}
    unique = {r["head"] for _, r in complete}
    summary = dict(
        plan=REGISTERED,
        image=IMAGE,
        inventory=src.INVENTORY,
        selection=src.summary(jobs),
        discovery=outcomes,
        exits=exits,
        repeats=12 * len(keep),
        confirmed=len(complete),
        projects=len({j["lib"] for j, r in complete}),
        unique_introductions=len(unique),
        introductions_also_sampled_as_repairs=len(unique & all_heads),
        introductions_in_pilot_versions=len(unique & pilot_versions),
        candidates_in_pilot_versions=sum(x["head"] in pilot_versions for x in jobs),
        confirmed_with_any_pilot_overlap=sum(
            bool({r["base"], r["head"], j["head"], j["base"]} & pilot_versions) for j, r in complete
        ),
        major_recall=None,
        precision=None,
        severity=None,
    )
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "run", "audit"))
    parser.add_argument("--partition", type=int, choices=range(4))
    args = parser.parse_args()
    if args.action == "run":
        run(args.partition)
    elif args.action == "freeze":
        freeze()
    else:
        audit()
