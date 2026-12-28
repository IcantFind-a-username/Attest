"""Run sequence boundary probes on the complete exposed development sample."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

import empty_sequence
import joint_policy as j
import transfer_replay as t
from container_pairing import _append, _digest, _git, _read_jsonl
from maintenance_nodes import OUTSIDE
from runtime_contract_shadow import archive
from transfer_repository import project

from attest.review.diffs import parse_diff
from attest.review.relation_shadow import MAX_FILES, MAX_SOURCE
from attest.review.relations import _module

HOME = j.CORPUS / "sequence-boundaries-v2"
PLAN = HOME / "requests.jsonl"
FROZEN = "90e865e46cdf46f448e5eaae7e2187332dbb8068636801c531f4dd24f0b3d33a"


def population():
    pairs = {}
    groups = j.cohort()
    for pair, role in groups.items():
        repo = j.traces.location(j.source(role)) / pair.library / "repo"
        pairs[pair] = repo
    recovered = set()
    for i, case in enumerate(t.population()):
        p = j.client.Pair(**case)
        recovered.add(p)
        pairs[p] = t.repository(case, t.WORK / str(i))
    if len(pairs) != 225 or len({p.head for p in pairs}) != len(pairs):
        raise ValueError("wrong population")
    return pairs, groups, recovered


def build(item):
    pair, repo = item
    jobs = []
    record = dict(
        pair=asdict(pair), jobs=jobs, skipped=0, clipped=False, runtime={"status": "empty"}
    )
    if repo.resolve() != repo or _git(repo, "rev-parse", pair.head + "^").strip() != pair.base:
        raise ValueError("different revision")
    if pair.library == "itsdangerous":
        return dict(record, runtime={"status": "scope"})
    names = _git(repo, "diff", "--name-only", pair.base, pair.head).splitlines()
    if any(OUTSIDE.search(f) for f in names):
        return dict(record, runtime={"status": "scope"})
    raw = _git(
        repo,
        "diff",
        "--no-ext-diff",
        "--no-renames",
        "--no-textconv",
        "-U0",
        pair.base,
        pair.head,
        "--",
        "*.py",
    )
    diff = parse_diff(raw)
    paths = sorted(p for p in diff.added_lines.keys() - diff.new_files if _module(p))
    record["skipped"] = max(len(paths) - MAX_FILES, 0)
    for path in paths[:MAX_FILES]:
        sources = [
            subprocess.check_output(
                ["git", "-C", repo, "cat-file", "blob", sha + ":" + path], timeout=30
            )
            for sha in [pair.base, pair.head]
        ]
        if max(map(len, sources)) > MAX_SOURCE:
            record["skipped"] += 1
            continue
        try:
            before, after = [s.decode("utf-8") for s in sources]
        except UnicodeDecodeError:
            record["skipped"] += 1
            continue
        for idea in empty_sequence.suggest(path, before, after, diff.added_lines[path]):
            if OUTSIDE.search(idea.name):
                record["skipped"] += 1
                continue
            if len(jobs) >= 2:
                record["clipped"] = True
                break
            jobs.append(
                dict(
                    pair=asdict(pair),
                    change=asdict(j.client.Change(path, idea.line, (idea.name,))),
                    unit=f"sequence-{pair.head}-{len(jobs)}",
                    diff=_digest(pair.diff(repo=repo)),
                    calls=[asdict(j.client.Call(idea.spec, "default", ("empty_" + idea.kind,)))],
                )
            )
    return record


def freeze():
    pairs, _, _ = population()
    HOME.mkdir(exist_ok=False)
    t.check_source(t.BOX / "frozen")
    with ThreadPoolExecutor(3) as pool:
        for i, (pair, row) in enumerate(zip(pairs, pool.map(build, pairs.items()), strict=True)):
            if row["jobs"]:
                work = HOME / str(i)
                shutil.copytree(t.BOX / "frozen", work)
                repo = t.repository(row["pair"], work)
                project(pairs[pair], repo, pair.base, pair.head)
                with tempfile.TemporaryDirectory() as d:
                    root = Path(d).resolve() / "base"
                    try:
                        archive(repo, pair.base, root)
                        row["runtime"] = j.runtime(root)
                    except ValueError:
                        row["runtime"] = {"status": "refused"}
                with (work / "requests.json").open("x") as dest:
                    json.dump(row, dest, sort_keys=True)
            _append(PLAN, row)
    rows = _read_jsonl(PLAN)
    print(t.digest(PLAN), len(rows), sum(len(r["jobs"]) for r in rows))
    print(Counter(r["runtime"]["status"] for r in rows))


def registered():
    pairs, groups, recovered = population()
    if t.digest(PLAN) != FROZEN:
        raise ValueError("different execution plan")
    records = _read_jsonl(PLAN)
    if [r["pair"] for r in records] != [asdict(p) for p in pairs]:
        raise ValueError("different changes")
    wanted = {HOME / str(i) for i, r in enumerate(records) if r["jobs"]}
    if set(HOME.iterdir()) != wanted | {PLAN}:
        raise ValueError("wrong sample inventory")
    for i, r in enumerate(records):
        if r["jobs"] and json.loads((HOME / str(i) / "requests.json").read_bytes()) != r:
            raise ValueError("different jobs")
    return pairs, groups, recovered, records


def run(phase):
    pairs, groups, recovered, records = registered()
    results = []
    for i, (p, r) in enumerate(zip(pairs, records, strict=True)):
        out = t.run_worker(HOME / str(i), r["pair"], phase, FROZEN) if r["jobs"] else []
        if len(out) != len(r["jobs"]):
            raise ValueError("missing outcome")
        results.append(
            dict(
                key=_digest(p.head),
                original=groups.get(p),
                recovered=p in recovered,
                runtime=r["runtime"],
                results=out,
                skipped=r["skipped"],
                clipped=r["clipped"],
            )
        )
    print(
        json.dumps(
            dict(
                plan=FROZEN,
                engine=t.SNAPSHOT,
                changes=len(results),
                calls=Counter(t["status"] for r in results for t in r["results"]),
                edges=results,
                precision=None,
                major_recall=None,
            ),
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "run", "audit"))
    mode = parser.parse_args().action
    if mode == "freeze":
        freeze()
    else:
        run(mode)
