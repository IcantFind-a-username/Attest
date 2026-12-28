"""Matched negative controls. Change only trailing spaces at each original anchor.

Keep the *entire* plan of calls and environments. A fresh temporary index and
unreferenced commit objects keep the checked-out files, index and refs intact.
These controls measure replay instability, not precision on intended changes.
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import subprocess
import tempfile
from dataclasses import asdict

from client_replay import RUNS, STUDY, Pair, build_plan, read_pairs, run_plan
from container_pairing import _digest, _git


def neutral_source(source: str, line: int) -> str:
    lines = source.splitlines(keepends=True)
    old = lines[line - 1]
    new = old.rstrip("\r\n")
    lines[line - 1] = new + " " + old[len(new) :]
    result = "".join(lines)
    if ast.dump(ast.parse(source, type_comments=True)) != ast.dump(
        ast.parse(result, type_comments=True)
    ):
        raise ValueError("control would change syntax")
    return result


def neutral_pair(pair: Pair, path: str, line: int) -> Pair:
    repo = pair.repo
    original = _git(repo, "show", f"{pair.base}:{path}")
    data = neutral_source(original, line)
    mode = _git(repo, "ls-tree", pair.base, "--", path).split()[0]
    if mode not in {"100644", "100755"}:
        raise ValueError("expected regular Python file")
    with tempfile.TemporaryDirectory() as scratch:

        def git(*args: str, contents: str = "") -> str:
            command = [
                "git",
                "-C",
                str(repo),
                "-c",
                "user.name=Attest control",
                "-c",
                "user.email=corpus@attest.invalid",
                *args,
            ]
            result = subprocess.run(
                command,
                input=contents,
                text=True,
                capture_output=True,
                check=True,
                env={**os.environ, "GIT_INDEX_FILE": os.path.join(scratch, "index")},
            )
            return result.stdout.strip()

        git("read-tree", pair.base)
        blob = git("hash-object", "-w", "--stdin", contents=data)
        git("update-index", "--cacheinfo", mode, blob, path)
        sha = git("commit-tree", git("write-tree"), "-p", pair.base, "-m", "Whitespace control")
    if _git(repo, "show", f"{sha}:{path}") != data:
        raise ValueError("control did not round-trip")
    return Pair(pair.library, pair.base, sha)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    args = parser.parse_args()
    if not re.fullmatch("[a-z0-9][a-z0-9-]{0,31}", args.run_id):
        parser.error("choose a fresh simple run id")
    plan = build_plan(read_pairs(), STUDY / "clients.jsonl")
    for job in plan:
        change = job["change"]
        pair = neutral_pair(Pair(**job["pair"]), change["path"], change["line"])
        job["pair"] = asdict(pair)
        job["diff"] = _digest(pair.diff())
    run_plan(RUNS / args.run_id, plan, args.workers)


if __name__ == "__main__":
    main()
