"""Materialize the exact two commit objects and their trees in a disposable input."""

from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path


def git(repo: Path, *args: str) -> bytes:
    return subprocess.check_output(
        ["git", "-C", str(repo), *args], timeout=120, stderr=subprocess.PIPE
    )


def only_pair(repo: Path, base: str, head: str) -> None:
    commits = set()
    for row in git(
        repo, "cat-file", "--batch-all-objects", "--batch-check=%(objecttype) %(objectname)"
    ).splitlines():
        kind, oid = row.decode("ascii").split()
        if kind == "commit":
            commits.add(oid)
        elif kind not in ("tree", "blob"):
            raise ValueError("unexpected object")
    if (
        commits != {base, head}
        or git(repo, "rev-parse", head + "^").decode().strip() != base
        or git(repo, "remote").strip()
        or (repo / ".git/objects/info/alternates").exists()
    ):
        raise ValueError("wrong historical projection")


def project(source: Path, repo: Path, base: str, head: str) -> None:
    if not all(re.fullmatch("[a-f0-9]{40}", s) for s in (base, head)):
        raise ValueError("expected full revisions")
    if git(source, "rev-parse", head + "^").decode().strip() != base:
        raise ValueError("wrong first parent")
    required = {base, head}
    for sha in (base, head):
        tree = git(source, "rev-parse", sha + "^{tree}").decode().strip()
        required.add(tree)
        for item in git(
            source, "ls-tree", "-rz", "-t", "--format=%(objecttype) %(objectname)", sha
        ).split(b"\0"):
            if not item:
                continue
            kind, name = item.decode("ascii").split()
            if kind in {"blob", "tree"}:
                required.add(name)
    repo.mkdir(parents=True, exist_ok=False)
    git(repo, "init", "-q")
    with tempfile.TemporaryFile(dir=repo.parent) as pack:
        subprocess.run(
            ["git", "-C", str(source), "pack-objects", "--stdout", "--no-reuse-delta"],
            input=("\n".join(sorted(required)) + "\n").encode(),
            stdout=pack,
            stderr=subprocess.PIPE,
            timeout=120,
            check=True,
        )
        pack.seek(0)
        subprocess.run(
            ["git", "-C", str(repo), "index-pack", "--stdin"],
            stdin=pack,
            capture_output=True,
            timeout=120,
            check=True,
        )
    only_pair(repo, base, head)
    for sha in (base, head):
        if git(repo, "rev-parse", sha + "^{tree}") != git(source, "rev-parse", sha + "^{tree}"):
            raise ValueError("source bytes changed")
