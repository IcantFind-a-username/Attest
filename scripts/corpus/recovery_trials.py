"""Reconstruct maintenance regressions in development projects. Refuse uncertain states."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from forward_oracles import archive, image_id, observe, provision_scm_version_file, same_node
from history_extension import IMAGE, TAG
from history_inputs import digest, git, read
from history_oracles import eligible, good, load, write
from recovery_inputs import HOME, IMPORT, PLAN, cohort

PHASE = HOME / "discovery"
FOLLOW = HOME / "repetitions"
FROZEN = "bd7bf16b3bce750fe7a7279d0fe5a71d1be982bc2ebfbd93a5a22c13b3b0c213"


def validated():
    if digest(PLAN) != FROZEN:
        raise ValueError("unexpected discovery sample")
    rows, excluded = cohort()
    jobs = read(PLAN)
    for case, job in zip(rows, jobs, strict=True):
        if any(case[k] != job[k] for k in ("base", "head", "lib")):
            raise ValueError("case drift")
        identities = {case["head"], case["base"]}
        identities.update(x for pair in job["edits"] for x in pair)
        if (identities & excluded and job["availability"] != "protected") or bool(
            job["selected"]
        ) != (job["availability"] == "ready"):
            raise ValueError("violated reservation")
    return jobs


def invoke(job, rev, targets, log):
    repo = HOME / job["lib"]
    context = dict(revision=rev, image=IMAGE, plan=FROZEN)
    try:
        with tempfile.TemporaryDirectory() as scratch:
            tree = Path(scratch).resolve() / "tree"
            archive(repo, rev, tree, timeout=60)
            for file, required in job["files"].items():
                data = git(repo, "show", job["head"] + ":" + file)
                if hashlib.sha256(data).hexdigest() != required:
                    raise AssertionError("oracle file changed")
                target = tree / file
                if (
                    not target.is_relative_to(tree)
                    or target.resolve() != target
                    or target.is_symlink()
                ):
                    return {**context, "unavailable": "indirect_path"}
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            provision_scm_version_file(tree)
            report = observe(tree, IMPORT[job["lib"]], targets, IMAGE, log, "project")
            if not isinstance(report.get("rows", {}), dict) or not all(
                isinstance(v, dict) for v in report.get("rows", {}).values()
            ):
                return {**context, "unavailable": "invalid_output"}
            return {**report, **context}
    except (
        OSError,
        ValueError,
        RuntimeError,
        RecursionError,
        TypeError,
        subprocess.SubprocessError,
    ) as exc:
        return {**context, "unavailable": type(exc).__name__}


def recorded(path, job, sha, nodes, run):
    if run:
        write(path, invoke(job, sha, nodes, path.with_suffix(".log")))
    obs = load(path)
    if (obs.get("revision"), obs.get("image"), obs.get("plan")) != (sha, IMAGE, FROZEN):
        raise ValueError("record mismatch")
    return obs


def locate(job, record):
    if not job["selected"]:
        return dict(reason=job["availability"])
    a, b = record(job["base"]), record(job["head"])
    nodes = sorted(n for n in good(a, "failed") & good(b, "passed") if eligible(n, job))[:32]
    if not nodes:
        return dict(reason="not_discriminating")
    edits = job["edits"]
    if not edits:
        return dict(reason="no_earlier_edit")
    lower = 0
    for upper in sorted({min(x, len(edits)) for x in (1, 2, 4, 8, 16, 32)}):
        passing = good(record(edits[upper - 1][0]), "passed").intersection(nodes)
        if passing:
            node = min(passing)
            break
        lower = upper
    else:
        return dict(reason="no_bracket")
    while upper - lower > 1:
        mid = (upper + lower) // 2
        obs = record(edits[mid - 1][0])
        if node in good(obs, "passed"):
            upper = mid
        elif node in good(obs, "failed"):
            lower = mid
        else:
            return dict(reason="interrupted")
    old, new = edits[upper - 1]
    if node not in good(record(old), "passed") or node not in good(record(new), "failed"):
        return dict(reason="not_adjacent")
    return dict(reason="boundary", base=old, head=new, node=node)


def discover(job, run):
    folder = PHASE / job["head"]
    if run:
        folder.mkdir()
    seen = {}

    def record(sha):
        if sha not in seen:
            seen[sha] = recorded(folder / (sha + ".json"), job, sha, job["selected"], run)
        return seen[sha]

    finding = locate(job, record)
    data = dict(**finding, fix=job["head"], calls=len(seen), plan=FROZEN)
    path = folder / "summary.json"
    if run:
        write(path, data)
        print(finding["reason"], len(seen), flush=True)
    if load(path) != data or {p.stem for p in folder.glob("*.json")} != set(seen) | {"summary"}:
        raise ValueError("discovery drift")
    return data, Counter(str(v.get("exit", "unavailable")) for v in seen.values())


def confirm(job, finding, run):
    folder = FOLLOW / job["head"]
    node = finding["node"]
    if not eligible(node, job):
        raise ValueError("wrong node")
    points = dict(base=finding["base"], head=finding["head"], parent=job["base"], fix=job["head"])
    for a, b in (("base", "head"), ("parent", "fix")):
        if git(HOME / job["lib"], "rev-parse", points[b] + "^").decode().strip() != points[a]:
            raise ValueError("not an introduction or repair")
    if run:
        folder.mkdir()
    checks = []
    expected = set()
    for i in range(3):
        trace = {}
        for name, sha in points.items():
            path = folder / f"{name}-{i}.json"
            expected.add(path)
            trace[name] = recorded(path, job, sha, [node], run)
        checks.append(
            same_node(trace, node)
            and all(
                value["local"] is True and set(value["rows"]) == {node} for value in trace.values()
            )
        )
    if set(folder.glob("*.json")) != expected:
        raise ValueError("wrong confirmation files")
    if run:
        print("stable" if all(checks) else "unstable", flush=True)
    return all(checks)


def study(action):
    jobs = validated()
    if action != "audit" and image_id(TAG) != IMAGE:
        raise ValueError("changed runtime")
    if action == "run":
        PHASE.mkdir()
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda j: discover(j, True), jobs))
        return
    if set(PHASE.iterdir()) != {PHASE / j["head"] for j in jobs}:
        raise ValueError("incomplete discovery")
    categories = Counter()
    exits = Counter()
    keep = []
    for job in jobs:
        found, codes = discover(job, False)
        categories[found["reason"]] += 1
        exits.update(codes)
        if found["reason"] == "boundary":
            keep.append((job, found))
    if action == "confirm":
        FOLLOW.mkdir()
        for job, found in keep:
            confirm(job, found, True)
        return
    if set(FOLLOW.iterdir()) != {FOLLOW / j["head"] for j, _ in keep}:
        raise ValueError("incomplete followup")
    accepted = [(j, r) for j, r in keep if confirm(j, r, False)]
    heads = {r["head"] for _, r in accepted}
    import call_audit

    previous = {c["head"] for c in call_audit.cases()}
    print(
        json.dumps(
            dict(
                plan=FROZEN,
                image=IMAGE,
                attempted=len(jobs),
                reasons=categories,
                discovery_exits=exits,
                followup=12 * len(keep),
                stable=len(accepted),
                distinct=len(heads),
                libraries=len({j["lib"] for j, _ in accepted}),
                previous=len(heads & previous),
                major_recall=None,
                precision=None,
            ),
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["run", "confirm", "audit"])
    study(parser.parse_args().action)
