"""Private development source projection. No future review gets the oracle identity."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from history_inputs import ROOT, digest, git, read
from history_oracles import load
from maintenance_nodes import OUTSIDE, affected

HOME = ROOT / ".attest/corpora/history-recovery"
PLAN = HOME / "jobs.jsonl"
SOURCE = {
    "omitted.json": "a3e0614a94f2604b09c0cfed7c30e894498b63d96b700665ce2002c11758a26c",
    "candidates.json": "f5cee7370cca53bd3802bdaa38f6bd98a12f728fcfdcb0f896443e6af72dd3f4",
    "refs.json": "4ea23d06db0e83b22e00d27b7ee4d0749f7bdcdf67af07d3313016f65ff070f2",
}
PACKAGES = {
    "attrs": ("attrs", "attr"),
    "jinja": ("jinja2",),
    "more-itertools": ("more_itertools",),
    "click": ("click",),
    "packaging": ("packaging",),
    "python-dotenv": ("dotenv",),
}
IMPORT = {**{k: v[0] for k, v in PACKAGES.items()}, "attrs": "attr"}


def cohort():
    if any(digest(HOME / name) != expected for name, expected in SOURCE.items()):
        raise ValueError("outside recovery study")
    for name, ref in load(HOME / "refs.json").items():
        if name not in PACKAGES or git(HOME / name, "rev-parse", "HEAD").decode().strip() != ref:
            raise ValueError("different history")
    return load(HOME / "candidates.json"), set(load(HOME / "omitted.json"))


def prior(job, avoid):
    repo = HOME / job["lib"]
    data = git(
        repo,
        "log",
        "--first-parent",
        "--max-count=180",
        "--diff-merges=first-parent",
        "--format=%x00%H %P%x00",
        "--name-only",
        "-z",
        job["base"],
    ).split(b"\0")
    chain = [[job["head"], job["base"]]]
    edits = []
    i = 1
    while i < len(data) and data[i]:
        child, *parents = data[i].decode("ascii").split()
        if child != chain[-1][1] or data[i + 1]:
            raise ValueError("broken ancestry")
        if not parents:
            break
        parent = parents[0]
        chain.append([child, parent])
        i += 2
        files = []
        while i < len(data) and data[i]:
            files.append(data[i].decode("utf-8", "surrogateescape").removeprefix("\n"))
            i += 1
        i += 1
        if parent in avoid or child in avoid or any(OUTSIDE.search(f) for f in files):
            continue
        if set(job["prod"]) & set(files):
            edits.append([parent, child])
            if len(edits) == 32:
                break
    return edits


def configure(row, avoid):
    data = dict(**row, selected=[], files={}, prod=[], prefixes=0, edits=[])
    base, head = row["base"], row["head"]
    if base in avoid or head in avoid:
        return dict(**data, availability="protected")
    repo = HOME / row["lib"]
    try:
        if git(repo, "rev-parse", head + "^").decode().strip() != base:
            raise ValueError("wrong parent")
        names = (
            git(
                repo,
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--name-only",
                "--diff-filter=AM",
                "-z",
                base,
                head,
            )
            .decode("utf-8", "surrogateescape")
            .split("\0")
        )
        if any(OUTSIDE.search(n) for n in names):
            return dict(**data, availability="scope")
        tests = []
        for name in names:
            if not re.fullmatch(r"(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_]+[.]py", name):
                continue
            parts = name.removeprefix("src/").split("/")
            if parts[-1].startswith("test_") or parts[-1].endswith("_test.py"):
                tests.append(name)
            elif parts[0] in PACKAGES[row["lib"]] and not {"tests", "test"} & set(parts):
                data["prod"].append(name)
        if not (tests and data["prod"]):
            return dict(**data, availability="missing")
        nodes = []
        for path in sorted(tests):
            ref = head + ":" + path
            if int(git(repo, "cat-file", "-s", ref)) > 512000:
                return dict(**data, availability="large")
            body = git(repo, "show", ref)
            data["files"][path] = hashlib.sha256(body).hexdigest()
            patch = git(
                repo, "diff", "--no-ext-diff", "--no-textconv", "-U0", base, head, "--", path
            )
            try:
                nodes.extend(affected(path, body, patch))
            except (ValueError, RecursionError, SyntaxError):
                return dict(**data, availability="unreadable")
        distinct = list(dict.fromkeys(nodes))
        data["prefixes"] = len(distinct)
        if distinct:
            data["edits"] = prior(data, avoid)
            data["selected"] = distinct[:32]
        return dict(**data, availability="ready" if distinct else "empty")
    except (OSError, subprocess.SubprocessError):
        return dict(**data, availability="unavailable")


def freeze():
    rows, avoid = cohort()
    with ThreadPoolExecutor(3) as pool, PLAN.open("x") as f:
        for i, j in enumerate(pool.map(lambda row: configure(row, avoid), rows), 1):
            print(json.dumps(j, sort_keys=True), file=f, flush=True)
            if not i % 100:
                print(i, flush=True)
    jobs = read(PLAN)
    print(
        digest(PLAN),
        Counter(j["availability"] for j in jobs),
        sum(len(x["selected"]) for x in jobs),
    )


if __name__ == "__main__":
    freeze()
