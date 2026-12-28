"""No repair, second-parent history or local configuration in the discovery input."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "corpus"))
from transfer_repository import git, only_pair, project  # noqa:E402

from attest.review.relation_shadow import _revision  # noqa:E402


def test_exact_first_parent_of_merge_no_future(tmp_path):
    source = tmp_path / "src"
    source.mkdir()
    git(source, "init", "-q", "-b", "main")

    def commit(*args):
        git(
            source,
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=test@example.test",
            "-c",
            "commit.gpgsign=false",
            *args,
        )
        return git(source, "rev-parse", "HEAD").decode().strip()

    (source / "item.py").write_text("a=1\n")
    git(source, "add", ".")
    base = commit("commit", "-m", "base")
    git(source, "switch", "-c", "feature")
    (source / "item.py").write_text("a=2\n")
    second = commit("commit", "-am", "feature")
    git(source, "switch", "main")
    head = commit("merge", "--no-ff", "feature", "-m", "merge")
    (source / "test_oracle.py").write_text("future=True\n")
    git(source, "add", ".")
    future = commit("commit", "-m", "later tests")
    target = tmp_path / "replay"
    project(source, target, base, head)
    only_pair(target, base, head)
    assert git(target, "diff", base, head) == git(source, "diff", base, head)
    for sha in (future, second):
        with pytest.raises(subprocess.CalledProcessError):
            git(target, "cat-file", "-e", sha + "^{commit}")
    with _revision(target, head) as tree:
        assert (tree / "item.py").read_text() == "a=2\n"
        assert not (tree / "test_oracle.py").exists()
    with pytest.raises(ValueError, match="first parent"):
        project(source, tmp_path / "other", second, head)
