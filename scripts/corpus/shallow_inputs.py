"""Copy the original merge and its immediate parents, validating every Git object."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from transfer_repository import git

from attest.review.diffs import resolve_merge_base


def allowed(source: Path, base: str, head: str, protected: set[str]) -> set[str]:
    if any(not re.fullmatch("[0-9a-f]{40}", x) for x in (base, head)):
        raise ValueError("full commit IDs required")
    parents = git(source, "show", "-s", "--format=%P", head).decode().split()
    if not parents or parents[0] != base:
        raise ValueError("changed first parent")
    commits = {head, *parents}
    return set() if commits & protected else commits


def check(source: Path, dest: Path, base: str, head: str, protected: set[str]) -> int:
    commits = allowed(source, base, head, protected)
    if (
        not commits
        or dest.resolve() != dest
        or git(dest, "remote").strip()
        or git(dest, "for-each-ref", "--format=%(refname)").strip()
        or (dest / ".git/objects/info/alternates").exists()
    ):
        raise ValueError("unexpected history or reference")
    expected = set(commits)
    for rev in sorted(commits):
        tree = git(source, "rev-parse", rev + "^{tree}")
        if tree != git(dest, "rev-parse", rev + "^{tree}"):
            raise ValueError("changed tree")
        expected.add(tree.decode().strip())
        for row in git(
            source, "ls-tree", "-rzt", "--format=%(objecttype) %(objectname)", rev
        ).split(b"\0"):
            if row:
                kind, oid = row.decode().split()
                if kind in {"blob", "tree"}:
                    expected.add(oid)
    objects = git(dest, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)").decode()
    if set(objects.split()) != expected:
        raise ValueError("missing or extra objects")
    cmd = (
        "diff",
        "--binary",
        "--full-index",
        "--abbrev=40",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        base,
        head,
    )
    if git(source, *cmd) != git(dest, *cmd) or resolve_merge_base(dest, base, head) != base:
        raise ValueError("merge base or patch changed")
    return len(commits)


def prepare(source: Path, dest: Path, base: str, head: str, protected: set[str]) -> int | None:
    source = source.resolve(strict=True)
    if not allowed(source, base, head, protected):
        return None
    dest.mkdir(exist_ok=False, parents=True)
    git(dest, "init", "-q")
    git(
        dest,
        "-c",
        "protocol.allow=never",
        "-c",
        "protocol.file.allow=always",
        "fetch",
        "--depth=2",
        "--no-tags",
        "--no-recurse-submodules",
        "--no-write-fetch-head",
        "--no-auto-maintenance",
        str(source),
        head,
    )
    return check(source, dest, base, head, protected)


def inspect(execute):
    import recovery_inputs as src
    import transfer_replay as t
    from history_inputs import digest
    from history_oracles import load, write

    inputs = t.population()
    reserved = set(load(src.HOME / "omitted.json")) | {j["head"] for j, r in t.confirmed()}
    if digest(t.PLAN) != t.REGISTERED or inputs != [row["pair"] for row in load(t.PLAN)]:
        raise ValueError("original set changed")
    folder = t.WORK.parent / "shallow-inputs-full"
    path = folder / "membership.json"
    if execute:
        folder.mkdir(exist_ok=False)
    data = []
    expected = {path}
    for i, row in enumerate(inputs):
        repo = src.HOME / row["library"]
        dest = folder / str(i)
        base, head = row["base"], row["head"]
        initial = resolve_merge_base(t.repository(row, t.WORK / str(i)), base, head)
        if initial is not None and initial != base:
            raise ValueError("prior base inconsistent")
        size = None
        if allowed(repo, base, head, reserved):
            expected.add(dest)
            fn = prepare if execute else check
            size = fn(repo, dest, base, head, reserved)
        data.append(dict(pair=row, original=initial is not None, commits=size))
    if execute:
        write(path, data)
    if load(path) != data or set(folder.iterdir()) != expected:
        raise ValueError("projection changed")
    print(
        json.dumps(
            dict(
                source=t.REGISTERED,
                ledger=digest(path),
                changes=len(data),
                previous_resolved=sum(r["original"] for r in data),
                resolved=sum(r["commits"] is not None for r in data),
                by_size=Counter(str(r["commits"]) for r in data),
                product_attempts=0,
                precision=None,
                major_recall=None,
            ),
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "audit"))
    inspect(parser.parse_args().action == "run")
