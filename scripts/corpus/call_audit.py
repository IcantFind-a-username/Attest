"""D-298: compatibility measurements on previously exposed revisions only."""

from __future__ import annotations

import argparse
import json
import re
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

import call_drift
import joint_policy as joint
from client_score import check_bundle_inventory, index_trials, verify_trial
from container_pairing import _append, _digest, _git, _read_jsonl
from maintenance_nodes import OUTSIDE
from runtime_contract_shadow import archive
from usage_audit import CORPUS, client

from attest.review.relations import _functions, _module
from attest.review.usage_traces import Target

HOME = CORPUS / "api-drift"
RAW = HOME / "proposals.jsonl"
FROZEN = HOME / "frozen.jsonl"
RUNS = HOME / "trials"
SAMPLE = "c359a0390476e60326a80f347d6d9d1d38175b469a04cbe1989aa3c42dbe6aac"
PROPOSALS = "0d67cad148b8ea876f7d80fa160f280ba2f2b8b84580ef0470637e2b7085d9e5"
REGISTERED = "9ef980222152e581b09aac2f877572683f9671522fc60ca846de0df1167011a0"


def cases():
    text = (HOME / "sample.json").read_text()
    if _digest(text) != SAMPLE:
        raise ValueError("unexpected history sample")
    return json.loads(text)


def source(case):
    pair = client.Pair(case["library"], case["base"], case["head"])
    repo = joint.traces.location(case["group"]) / pair.library / "repo"
    if (
        case["quarantined"]
        or repo.resolve() != repo
        or _git(repo, "rev-parse", pair.head + "^").strip() != pair.base
    ):
        raise ValueError("invalid request")
    return pair, repo


def propose(case):
    record = dict(case=case, jobs=[], drifts=0, errors=0, clipped=False)

    def done(state):
        return {**record, "state": state}

    if case["quarantined"]:
        return done("reserved")
    if case["library"] == "itsdangerous":
        return done("scope")
    edge, repo = source(case)
    names = _git(repo, "diff", "--name-only", edge.base, edge.head).splitlines()
    if any(OUTSIDE.search(f) for f in names):
        return done("scope")
    modified = _git(
        repo, "diff", "--diff-filter=M", "--name-only", edge.base, edge.head
    ).splitlines()
    drifts = []
    for path in sorted(p for p in modified if _module(p)):
        try:
            before = _git(repo, "show", edge.base + ":" + path)
            after = _git(repo, "show", edge.head + ":" + path)
            if max(len(before), len(after)) > 512000:
                record["errors"] += 1
                continue
            old, new = _functions(before), _functions(after)
            patch = _git(
                repo,
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "-U0",
                edge.base,
                edge.head,
                "--",
                path,
            )
            changed = [
                (int(a), int(a) + int(b or 1))
                for a, b in re.findall(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", patch, re.M)
            ]
            for name in sorted(old.keys() & new.keys()):
                left, right = old[name], new[name]
                if (
                    left.decorator_list
                    or right.decorator_list
                    or OUTSIDE.search(name)
                    or call_drift.fingerprint(left) == call_drift.fingerprint(right)
                ):
                    continue
                line = next(
                    (
                        max(a, right.lineno)
                        for a, b in changed
                        if a < b and a <= (right.end_lineno or right.lineno) and b > right.lineno
                    ),
                    None,
                )
                if line:
                    drifts.append((Target(path, line, (name,)), left, right))
        except (RecursionError, ValueError, SyntaxError):
            record["errors"] += 1
    record["drifts"] = len(drifts)
    if not drifts:
        return done("no_drift")
    with tempfile.TemporaryDirectory() as d:
        tree = Path(d).resolve() / "base"
        try:
            archive(repo, edge.base, tree)
        except ValueError:
            return done("archive_refusal")
        found, clipped, errors = call_drift.find(tree, drifts)
    record["errors"] += errors
    record["clipped"] = clipped
    for i, (target, spelling, basis, why, spec) in enumerate(found):
        evidence = f"{basis}_{spelling}_{why}"
        record["jobs"].append(
            dict(
                unit=edge.head + "-a" + str(i),
                pair=asdict(edge),
                change=asdict(target),
                diff=_digest(edge.diff(repo=repo)),
                calls=[asdict(client.Call(spec, "default", (evidence,)))],
            )
        )
    return done("planned" if found else "no_closed_call")


def proposals():
    if RAW.exists():
        raise ValueError("prior scan")
    with ThreadPoolExecutor(4) as pool:
        for i, row in enumerate(pool.map(propose, cases()), 1):
            _append(RAW, row)
            if i % 200 == 0:
                print(i, flush=True)
    data = _read_jsonl(RAW)
    print(
        _digest(RAW.read_text()),
        Counter(r["state"] for r in data),
        sum(len(r["jobs"]) for r in data),
    )


def validate(path, expected):
    if _digest(path.read_text()) != expected:
        raise ValueError("wrong plan")
    rows = _read_jsonl(path)
    for r, c in zip(rows, cases(), strict=True):
        if (
            r["case"] != c
            or len(r["jobs"]) > 2
            or bool(r["jobs"]) != (r["state"] == "planned")
            or (c["quarantined"] and r["state"] != "reserved")
        ):
            raise ValueError("different sample")
        for i, job in enumerate(r["jobs"]):
            if (
                job["unit"] != c["head"] + "-a" + str(i)
                or any(job["pair"][k] != c[k] for k in ("base", "head", "library"))
                or len(job["calls"]) != 1
            ):
                raise ValueError("job reassigned")
    return rows


def freeze():
    if FROZEN.exists():
        raise ValueError("already frozen")
    for r in validate(RAW, PROPOSALS):
        runtime = {"status": "empty"}
        if r["jobs"]:
            p, repo = source(r["case"])
            with tempfile.TemporaryDirectory() as d:
                tree = Path(d).resolve() / "base"
                archive(repo, p.base, tree)
                runtime = joint.runtime(tree)
            print(p.library, runtime["status"], len(r["jobs"]), flush=True)
        _append(FROZEN, dict(**r, runtime=runtime))
    print(_digest(FROZEN.read_text()))


def registered():
    inputs = validate(RAW, PROPOSALS)
    rows = validate(FROZEN, REGISTERED)
    if any(
        {k: v for k, v in row.items() if k != "runtime"} != old
        for row, old in zip(rows, inputs, strict=True)
    ):
        raise ValueError("changed requests")
    return rows


def trials(execute):
    rows = registered()
    if execute:
        RUNS.mkdir()
    expected = set()
    output = []
    for r in rows:
        c = r["case"]
        items = []
        image = r["runtime"].get("image")
        if execute and r["jobs"]:
            p, repo = source(c)
            diff = _digest(p.diff(repo=repo))
            if image:
                ref = client.ContainerImage(image, image)
                backend = client.BackendSelection(
                    client.ContainerAdapter(ref), client.CONTAINER_PROFILE, "api-drift", ref
                )
        for job in r["jobs"]:
            root = RUNS / job["unit"]
            expected.add(root)
            track = root / "trials.jsonl"
            if execute:
                if diff != job["diff"]:
                    raise ValueError("unregistered patch")
                (root / p.library).mkdir(parents=True, exist_ok=False)
                if image:
                    t = client.execute(root, REGISTERED, job, 0, backend, repo)
                else:
                    t = dict(
                        index=0,
                        unit=job["unit"],
                        plan=REGISTERED,
                        certification="backend_unavailable",
                        receipt="",
                        bundle="",
                    )
                _append(track, t)
                print(c["group"], t["certification"], flush=True)
            data = _read_jsonl(track)
            index_trials([job], data, REGISTERED)
            check_bundle_inventory(root, data)
            (t,) = data
            if t.get("image") != image or bool(image) == (
                t["certification"] == "backend_unavailable"
            ):
                raise ValueError("unregistered runtime")
            if t["certification"] == "accepted":
                verify_trial(root, client.Pair(**job["pair"]), job, t, job["change"])
            items.append(
                dict(
                    status=joint.reason(t),
                    source=job["calls"][0]["sources"][0],
                    receipt=t["receipt"],
                    base=t.get("base", []),
                    head=t.get("head", []),
                    elapsed=t.get("seconds"),
                )
            )
        output.append(
            dict(
                role=c["group"],
                key=_digest(c["head"]),
                library=c["library"],
                status=r["state"],
                count=r["drifts"],
                clipped=r["clipped"],
                errors=r["errors"],
                runtime=r["runtime"],
                results=items,
            )
        )
    if set(RUNS.iterdir()) != expected:
        raise ValueError("altered ledger")
    if execute:
        return
    totals = {}
    for group in sorted({r["role"] for r in output}):
        sample = [r for r in output if r["role"] == group]
        outcomes = [x for r in sample for x in r["results"]]
        totals[group] = dict(
            edges=len(sample),
            stages=Counter(r["status"] for r in sample),
            calls=len(outcomes),
            outcomes=Counter(x["status"] for x in outcomes),
            sealed_edges=sum(any(t["receipt"] for t in r["results"]) for r in sample),
        )
    print(
        json.dumps(
            dict(
                sample=SAMPLE,
                selection=PROPOSALS,
                plan=REGISTERED,
                totals=totals,
                rows=output,
                precision=None,
                major_recall=None,
            ),
            sort_keys=True,
            indent=2,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["proposals", "freeze", "run", "audit"])
    {
        "proposals": proposals,
        "freeze": freeze,
        "run": lambda: trials(True),
        "audit": lambda: trials(False),
    }[parser.parse_args().action]()
