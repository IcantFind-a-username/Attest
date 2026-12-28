"""E-02 offline qualification. No reviewer runs, publishing, or label inference."""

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
from forward_oracles import archive, image_id, observe, provision_scm_version_file, same_node
from maintenance_nodes import OUTSIDE

REGISTERED = "7098ec61e13afb1e9217855e58cb117f4050a4a4f477753f97deb3b72e3c538d"
IMAGE = "sha256:060483c926c2bb674d9c8ef913892ce9a539c24c1a2a938d8b928e16743b57d0"
EXPERIMENT = src.HOME / "initial"
REPLAYS = src.HOME / "confirmation"


def read_plan():
    if src.digest(src.PLAN) != REGISTERED:
        raise ValueError("wrong oracle plan")
    rows = src.inventory()
    jobs = src.read(src.PLAN)
    for r, j in zip(src.select(rows), jobs, strict=True):
        if any(r[k] != j[k] for k in ("base", "lib", "head", "status")):
            raise ValueError("changed case list")
    return jobs, src.check_history(rows)


def write(path, data):
    with path.open("x") as f:
        json.dump(data, f, sort_keys=True)


def load(path):
    return json.loads(path.read_text())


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
            return {**result, "revision": rev}
    except (
        ValueError,
        OSError,
        RuntimeError,
        subprocess.SubprocessError,
        TypeError,
        RecursionError,
    ) as error:
        return {"revision": rev, "unavailable": type(error).__name__}


def eligible(node, job):
    return (
        len(node) <= 400
        and node.isascii()
        and node.isprintable()
        and not OUTSIDE.search(node)
        and node.split("[", 1)[0] in job["selected"]
        and ".." not in node
        and not any(c in node for c in ("@", "\\", "\x00"))
    )


def good(result, expect):
    if result.get("local") is not True or result.get("exit") not in (
        (0, 1) if expect == "passed" else (1,)
    ):
        return set()
    return {
        key
        for key, row in result.get("rows", {}).items()
        if not row.get("invalid")
        and row.get("setup") == row.get("teardown") == "passed"
        and row.get("call") == expect
    }


def search(job, prior, run):
    if not job["selected"]:
        return dict(reason=job["availability"])
    parent = run(job["base"])
    fix = run(job["head"])
    possibilities = sorted(
        n for n in good(parent, "failed") & good(fix, "passed") if eligible(n, job)
    )
    info = dict(candidates=len(possibilities))
    if not possibilities:
        return dict(reason="no_node", **info)
    candidates = src.edits(job, prior)
    if not candidates:
        return dict(reason="no_prior", **info)
    start = 0
    for stop in sorted({min(len(candidates), i) for i in (1, 2, 4, 8, 16, 32)}):
        possible = good(run(candidates[stop - 1][0]), "passed").intersection(possibilities[:32])
        if possible:
            node = min(possible)
            break
        start = stop
    else:
        return dict(reason="no_bracket", **info)
    while stop > start + 1:
        mid = (start + stop) // 2
        result = run(candidates[mid - 1][0])
        if node in good(result, "passed"):
            stop = mid
        elif node in good(result, "failed"):
            start = mid
        else:
            return dict(reason="interrupted", **info)
    before, after = candidates[stop - 1]
    if node not in good(run(before), "passed") or node not in good(run(after), "failed"):
        return dict(reason="no_adjacent", **info)
    return dict(reason="boundary", base=before, head=after, node=node, **info)


def explore(job, history, execute_now):
    root = EXPERIMENT / job["head"]
    if execute_now:
        root.mkdir()
    data = {}

    def record(revision):
        if revision not in data:
            result = root / (revision + ".json")
            if execute_now:
                write(result, execute(job, revision, job["selected"], result.with_suffix(".log")))
            d = load(result)
            if d.get("revision") != revision:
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
    folder = REPLAYS / job["head"]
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
            if current.get("revision") != revision:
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


def audit(action):
    jobs, history = read_plan()
    if action != "audit" and image_id("attest-base-observe:1") != IMAGE:
        raise ValueError("no observer runtime")
    if action == "run":
        EXPERIMENT.mkdir(exist_ok=False)
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(lambda j: explore(j, history, True), jobs))
        return
    if set(EXPERIMENT.iterdir()) != {EXPERIMENT / j["head"] for j in jobs}:
        raise ValueError("incomplete study")
    reports = Counter()
    exits = Counter()
    keep = []
    for item in jobs:
        report, codes = explore(item, history, False)
        reports[report["reason"]] += 1
        exits.update(codes)
        if report["reason"] == "boundary":
            keep.append((item, report))
    if action == "confirm":
        REPLAYS.mkdir(exist_ok=False)
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda p: repeat(*p, True), keep))
        return
    if set(REPLAYS.iterdir()) != {REPLAYS / j["head"] for j, r in keep}:
        raise ValueError("missing followup")
    yes = [(j, r) for j, r in keep if repeat(j, r, False)]
    all_repairs = {j["head"] for j in jobs}
    print(
        json.dumps(
            dict(
                plan=REGISTERED,
                image=IMAGE,
                inventory=src.INVENTORY,
                ledger=src.REPOSITORIES,
                selection=src.summary(jobs),
                discovery=reports,
                exits=exits,
                checks=12 * len(keep),
                confirmed=len(yes),
                unique_introductions=len({r["head"] for _, r in yes}),
                projects=len({j["lib"] for j, r in yes}),
                also_in_pilot=len({r["head"] for _, r in yes} & all_repairs),
                severity_labels=None,
                precision=None,
                major_recall=None,
            ),
            sort_keys=True,
            indent=2,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["run", "confirm", "audit"])
    audit(parser.parse_args().action)
