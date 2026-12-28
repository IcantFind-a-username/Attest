"""Build private E-02 opportunities from a pinned, role-isolated git inventory."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

from forward_oracles import ROOT
from maintenance_nodes import affected

BASE = ROOT / ".attest/corpora/independent-history"
HOME = BASE / "pilot"
PLAN = HOME / "plan.jsonl"
INVENTORY = "9502b72687f6915c94e51383d3c88438ae47edee1ca5916417705c7032b39c50"
REPOSITORIES = "1dedd9ac20489e108c7d12fd4cc72513abfebb6038d8da0710cce92b216504b1"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git(repo, *args):
    return subprocess.check_output(
        ["git", "-C", str(repo), *args], timeout=60, stderr=subprocess.DEVNULL
    )


def read(path):
    return [json.loads(t) for t in path.read_text().splitlines()]


def inventory():
    path = BASE / "inventory.jsonl"
    ledger = BASE / "ledger.json"
    if digest(path) != INVENTORY or digest(ledger) != REPOSITORIES:
        raise ValueError("unknown source cohort")
    for row in json.loads(ledger.read_bytes()):
        if row.get("status") != "pinned":
            continue
        repo = BASE / row["module"]
        if repo.resolve() != repo or git(repo, "rev-parse", "HEAD").decode().strip() != row["sha"]:
            raise ValueError("source drift")
    rows = read(path)
    if len(rows) != 17008 or sum(r["status"] == "paired" for r in rows) != 2389:
        raise ValueError("wrong population")
    return rows


def select(rows):
    projects = defaultdict(list)
    for r in rows:
        if r["status"] == "paired":
            projects[r["lib"]].append(r)
    return [r for k, v in sorted(projects.items()) for r in sorted(v, key=lambda x: x["head"])[:8]]


def configure(r):
    repo = BASE / r["lib"]
    job = dict(**r, selected=[], files={}, prefixes=0)
    if git(repo, "rev-parse", r["head"] + "^").decode().strip() != r["base"]:
        raise ValueError("wrong repair parent")
    files = set(
        git(
            repo,
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--diff-filter=AM",
            "--name-only",
            "-z",
            r["base"],
            r["head"],
        )
        .decode("utf-8", "surrogateescape")
        .split("\0")
    )
    job["prod"] = [n for n in r["prod"] if n in files]
    job["tests"] = [n for n in r["tests"] if n in files]
    if not job["prod"] or not job["tests"]:
        return dict(**job, availability="missing")
    targets = []
    for path in job["tests"]:
        if not re.fullmatch(r"(?:[a-zA-Z0-9_]+/)*[a-zA-Z0-9_]+[.]py", path):
            return dict(**job, availability="unknown_path")
        ref = r["head"] + ":" + path
        if int(git(repo, "cat-file", "-s", ref)) > 512 * 1024:
            return dict(**job, availability="large_test")
        data = git(repo, "show", ref)
        job["files"][path] = hashlib.sha256(data).hexdigest()
        diff = git(
            repo, "diff", "--no-ext-diff", "--no-textconv", "-U0", r["base"], r["head"], "--", path
        )
        try:
            targets.extend(affected(path, data, diff))
        except (ValueError, SyntaxError, RecursionError):
            return dict(**job, availability="unreadable")
    names = list(dict.fromkeys(targets))
    job.update(prefixes=len(names), selected=names[:32], availability="ready" if names else "empty")
    return job


def check_history(rows):
    prior = defaultdict(list)
    for r in rows:
        prior[r["lib"]].append(r)
    for chain in prior.values():
        for a, b in zip(chain, chain[1:], strict=False):
            if a["base"] != b["head"]:
                raise ValueError("nonlinear inventory")
    return prior


def edits(r, history):
    chain = history[r["lib"]]
    offset = next(i for i, item in enumerate(chain) if item["head"] == r["head"])
    result = []
    for item in chain[offset + 1 : offset + 181]:
        if item["status"] not in ("paired", "no_test"):
            continue
        if set(item["prod"]) & set(r["prod"]):
            result.append((item["base"], item["head"]))
    return result[:32]


def freeze():
    rows = inventory()
    check_history(rows)
    jobs = select(rows)
    if len(set(r["head"] for r in jobs)) != len(jobs):
        raise ValueError("duplicate assignment")
    HOME.mkdir(exist_ok=False)
    with ThreadPoolExecutor(4) as pool, PLAN.open("x") as f:
        for job in pool.map(configure, jobs):
            print(json.dumps(job, sort_keys=True), file=f, flush=True)
    print(summary(read(PLAN)), digest(PLAN))


def summary(data):
    return dict(
        count=len(data),
        projects=len({r["lib"] for r in data}),
        status=Counter(r["availability"] for r in data),
        prefixes=sum(len(r["selected"]) for r in data),
        clipped=sum(r["prefixes"] > 32 for r in data),
    )


if __name__ == "__main__":
    freeze()
