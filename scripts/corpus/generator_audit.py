"""Run a prefix-only intervention on exposed development calls, using D-311's worker."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

import development_policy as d
import transfer_replay as t
from generator_consumption import consume
from history_oracles import load, write
from transfer_repository import git, only_pair, project

from attest.review.probe import ProbeSpec

HOME = d.HOME.parent / "generator-consumption"
PLAN = HOME / "plan.json"
REGISTERED = "d6e025fc6f521bc76c11dbde52637b5d926631fd38097b5dc3d5734c83a555d6"


def assemble():
    if t.digest(d.PLAN) != d.REGISTERED:
        raise ValueError("unknown starting plan")
    original = load(d.PLAN)
    if len(original) != 225 or sum(len(r["jobs"]) for r in original) != 98:
        raise ValueError("incomplete source")
    for i, record in enumerate(original):
        p = d.j.client.Pair(**record["pair"])
        source = t.repository(record["pair"], d.HOME / str(i))
        calls = []
        if record["jobs"]:
            only_pair(source, p.base, p.head)
            if record["runtime"]["status"] == "scope":
                raise ValueError("out of scope")
        for n, job in enumerate(record["jobs"]):
            (call,) = job["calls"]
            if call["sources"] != ["base_function"]:
                continue
            path = job["change"]["path"]
            old = git(source, "cat-file", "blob", p.base + ":" + path).decode()
            package = str(Path(path).with_name("__init__.py"))
            try:
                init = git(source, "cat-file", "blob", p.base + ":" + package).decode()
            except subprocess.CalledProcessError:
                init = None
            spec = consume(path, old, ProbeSpec(**call["spec"]), init)
            if spec is None:
                continue
            wrapped = dict(call, spec=asdict(spec), sources=["generator_prefix"])
            calls.append(dict(job, unit=f"prefix-{p.head}-{n}", calls=[wrapped]))
        yield dict(
            pair=record["pair"], jobs=calls, runtime=record["runtime"], original=len(record["jobs"])
        )


def freeze():
    t.check_source(t.BOX / "frozen")
    rows = list(assemble())
    HOME.mkdir()
    for i, record in enumerate(rows):
        if not record["jobs"]:
            continue
        p = d.j.client.Pair(**record["pair"])
        source = t.repository(record["pair"], d.HOME / str(i))
        work = HOME / str(i)
        shutil.copytree(t.BOX / "frozen", work)
        repo = t.repository(record["pair"], work)
        project(source, repo, p.base, p.head)
        d.check_projection(p, source, repo, record)
        write(work / "requests.json", record)
    write(PLAN, rows)
    print(t.digest(PLAN), len(rows), Counter(len(r["jobs"]) for r in rows))


def records():
    if t.digest(PLAN) != REGISTERED:
        raise ValueError("unregistered inputs")
    rows = load(PLAN)
    if rows != list(assemble()):
        raise ValueError("different calls")
    if set(HOME.iterdir()) != {HOME / str(i) for i, r in enumerate(rows) if r["jobs"]} | {PLAN}:
        raise ValueError("unregistered workspace")
    return rows


def evaluate(action):
    rows = records()

    def worker(item):
        i, row = item
        if not row["jobs"]:
            return []
        work = HOME / str(i)
        if row != load(work / "requests.json"):
            raise ValueError("wrong requests")
        return t.run_worker(work, row["pair"], action, REGISTERED)

    output = []
    with ThreadPoolExecutor(2) as pool:
        for row, results in zip(rows, pool.map(worker, enumerate(rows)), strict=True):
            if len(results) != len(row["jobs"]):
                raise ValueError("lost observation")
            if results:
                output.append(dict(key=d._digest(row["pair"]["head"]), results=results))
    trials = [trial for entry in output for trial in entry["results"]]
    print(
        json.dumps(
            dict(
                plan=REGISTERED,
                source=d.REGISTERED,
                changes=len(rows),
                input_calls=sum(r["original"] for r in rows),
                excluded=sum(r["runtime"]["status"] == "scope" for r in rows),
                selected_changes=len(output),
                selected_calls=len(trials),
                outcomes=Counter(t["status"] for t in trials),
                results=output,
                major_recall=None,
                precision=None,
            ),
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "run", "audit"))
    arg = parser.parse_args().action
    if arg == "freeze":
        freeze()
    else:
        evaluate(arg)
