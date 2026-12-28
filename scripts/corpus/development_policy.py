"""One new, complete offline execution of immutable exposed discovery recipes."""

from __future__ import annotations

import argparse
import json
import re
import shutil
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict

import copy_audit as state
import joint_policy as j
import sequence_audit as empty
import transfer_replay as t
from container_pairing import _digest, _read_jsonl
from history_oracles import load, write
from transfer_repository import git, project

HOME = j.CORPUS / "development-policy-aligned"
PLAN = HOME / "plan.json"
REGISTERED = "8473a602a66dc50bfe4bdb58cf2bfc8d63a3a6292d0e6984dbbd684d01d26d5d"


def assemble():
    if (
        t.digest(t.PLAN) != t.REGISTERED
        or t.digest(empty.PLAN) != empty.FROZEN
        or t.digest(state.PLAN) != state.REGISTERED
    ):
        raise ValueError("unexpected input manifest")
    earlier = {r["pair"]["head"]: r for r in j.read(j.FROZEN_PLAN)}
    for row in load(t.PLAN):
        if earlier.setdefault(row["pair"]["head"], row) != row:
            raise ValueError("incompatible original projections")
    repos, _, _ = state.population()
    if set(earlier) != {p.head for p in repos}:
        raise ValueError("different census")
    for (p, repo), seq, copy in zip(
        repos.items(), _read_jsonl(empty.PLAN), _read_jsonl(state.PLAN), strict=True
    ):
        row = earlier[p.head]
        if seq["pair"] != row["pair"] or row["pair"] != asdict(p) or copy["key"] != _digest(p.head):
            raise ValueError("wrong pair")
        if (seq["runtime"]["status"] == "scope") != (copy["state"] == "scope"):
            raise ValueError("different scope")
        if copy["state"] == "scope":
            yield dict(
                pair=asdict(p),
                jobs=[],
                runtime={"status": "scope"},
                excluded=len(row["jobs"]),
                clipped=False,
            )
            continue
        jobs = []
        environments = []
        for chunk in (row, seq):
            if chunk["jobs"]:
                environments.append(chunk["runtime"])
                jobs.extend(chunk["jobs"])
        if copy["requests"]:
            environments.append(copy["runtime"])
            for probe in state.recorded(p, repo, copy):
                jobs.append(
                    dict(
                        pair=asdict(p),
                        diff=_digest(p.diff(repo=repo)),
                        change=asdict(
                            j.client.Change(probe.path, probe.changed[0], (probe.symbol,))
                        ),
                        calls=[asdict(j.client.Call(probe.probe(1), "default", ("deep_copy",)))],
                    )
                )
        if environments and any(r != environments[0] for r in environments):
            raise ValueError("no common image")
        unique = {}
        for job in jobs:
            (call,) = job["calls"]
            unique.setdefault(
                (job["change"]["path"], json.dumps(call["spec"], sort_keys=True)), job
            )
        selected = [
            dict(job, unit=f"dev-{p.head}-{i}") for i, job in enumerate(list(unique.values())[:9])
        ]
        yield dict(
            pair=asdict(p),
            jobs=selected,
            runtime=environments[0] if environments else row["runtime"],
            excluded=0,
            clipped=len(unique) > 9
            or bool(row.get("clipped"))
            or seq["clipped"]
            or copy["clipped"],
            duplicates=len(jobs) - len(unique),
        )


def check_projection(p, source, repo, record):
    original = p.diff(repo=source)
    if any(job["diff"] != _digest(original) for job in record["jobs"]):
        raise ValueError("original recipe drift")
    opts = (
        "diff",
        "--binary",
        "--full-index",
        "--abbrev=40",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        p.base,
        p.head,
    )
    if git(source, *opts) != git(repo, *opts):
        raise ValueError("changed source patch")
    if original != p.diff(repo=repo):
        lengths = [len(s) for s in re.findall(r"^index ([a-f0-9]+)[.][.]", original, re.M)]
        if not lengths or not 4 <= min(lengths) <= 40:
            raise ValueError("no stable abbreviation")
        git(repo, "config", "--local", "core.abbrev", str(min(lengths)))
    if original != p.diff(repo=repo):
        raise ValueError("projected patch digest changed")


def freeze():
    t.check_source(t.BOX / "frozen")
    HOME.mkdir(exist_ok=False)
    records = list(assemble())
    pairs, _, _ = state.population()
    for i, ((p, source), record) in enumerate(zip(pairs.items(), records, strict=True)):
        if not record["jobs"]:
            continue
        work = HOME / str(i)
        shutil.copytree(t.BOX / "frozen", work)
        repo = t.repository(record["pair"], work)
        project(source, repo, p.base, p.head)
        check_projection(p, source, repo, record)
        write(work / "requests.json", record)
    write(PLAN, records)
    print(
        t.digest(PLAN),
        len(records),
        sum(len(r["jobs"]) for r in records),
        Counter(r["runtime"]["status"] for r in records),
    )


def registered():
    if t.digest(PLAN) != REGISTERED:
        raise ValueError("changed plan")
    rows = load(PLAN)
    if rows != json.loads(json.dumps(list(assemble()))):
        raise ValueError("different recipes")
    planned = {HOME / str(i) for i, r in enumerate(rows) if r["jobs"]}
    if set(HOME.iterdir()) != planned | {PLAN}:
        raise ValueError("unregistered work")
    return rows


def evaluate(action):
    records = registered()
    pairs, groups, recovered = state.population()

    def worker(item):
        i, row = item
        if not row["jobs"]:
            return []
        work = HOME / str(i)
        if load(work / "requests.json") != row:
            raise ValueError("different calls")
        return t.run_worker(work, row["pair"], action, REGISTERED)

    output = []
    with ThreadPoolExecutor(2) as pool:
        for p, r, trials in zip(pairs, records, pool.map(worker, enumerate(records)), strict=True):
            if len(trials) != len(r["jobs"]):
                raise ValueError("lost outcomes")
            role = groups.get(p)
            group = (
                "recovered"
                if p in recovered
                else "extra"
                if role in ("additional", "secondary")
                else role
            )
            output.append(
                dict(
                    key=_digest(p.head),
                    role=group,
                    original=role,
                    runtime=r["runtime"],
                    clipped=r["clipped"],
                    excluded=r["excluded"],
                    results=trials,
                )
            )
    totals = {}
    for kind in ["all", "boundary", "recovered", "repair", "survival", "extra"]:
        rows = [r for r in output if kind == "all" or r["role"] == kind]
        totals[kind] = dict(
            changes=len(rows),
            nonempty=sum(bool(r["results"]) for r in rows),
            attempts=sum(len(r["results"]) for r in rows),
            receipts=sum(any(a["sealed"] for a in r["results"]) for r in rows),
            decisions=Counter(a["status"] for r in rows for a in r["results"]),
            runtimes=Counter(r["runtime"]["status"] for r in rows),
        )
    if sum(v["changes"] for k, v in totals.items() if k != "all") != 225:
        raise ValueError("missing roles")
    print(
        json.dumps(
            dict(
                plan=REGISTERED,
                source=t.SNAPSHOT,
                totals=totals,
                rows=output,
                major_recall=None,
                precision=None,
            ),
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument("action", choices=("freeze", "run", "audit"))
    mode = command.parse_args().action
    if mode == "freeze":
        freeze()
    else:
        evaluate(mode)
