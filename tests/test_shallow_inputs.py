"""A complete merge boundary with no references past the review date."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "corpus"))
from shallow_inputs import check, prepare  # noqa: E402
from transfer_repository import git  # noqa: E402


def _commit(source, *args):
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


@pytest.mark.parametrize("merge", [False, True])
def test_includes_only_current_tree_and_direct_parents(tmp_path, merge):
    src = tmp_path / "source"
    src.mkdir()
    git(src, "init", "-q", "-b", "main")

    def commit(name):
        (src / (name + ".py")).write_text(name + "=1\n")
        git(src, "add", ".")
        return _commit(src, "commit", "-qm", name)

    old = commit("initial")
    base = commit("previous")
    if merge:
        git(src, "switch", "-qc", "branch")
        side = commit("change")
        git(src, "switch", "-q", "main")
        head = _commit(src, "merge", "--no-ff", "-qm", "merge", "branch")
    else:
        head = commit("change")
    repair = commit("future")
    git(src, "tag", "unavailable_tag", repair)
    copy = tmp_path / "projection"
    assert prepare(src, copy, base, head, {repair}) == 2 + int(merge)
    assert git(copy, "merge-base", base, head).decode().strip() == base
    assert not git(copy, "tag", "-l")
    assert not git(copy, "remote")
    for unused in [old, repair]:
        assert (
            git(copy, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)").find(
                unused.encode()
            )
            < 0
        )
    if merge:
        assert prepare(src, tmp_path / "denied", base, head, {side}) is None
        assert not (tmp_path / "denied").exists()
    git(copy, "hash-object", "-w", str(src / "future.py"))
    with pytest.raises(ValueError, match="extra"):
        check(src, copy, base, head, {repair})
