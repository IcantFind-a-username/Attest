"""Observed old argument names are hypotheses only, never a finding."""

from __future__ import annotations

from pathlib import Path

import pytest

from attest.review.client_pairs import windows
from attest.review.position_pairs import position_pairs


def find(tmp_path, old, new, call, *, name="export", limit=2):
    folder = tmp_path / "src" / "lib"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "__init__.py").write_text("from .items import export\n")
    before = f"def export({old}):\n    return None\n"
    after = f"def export({new}):\n    return 1\n"
    (folder / "items.py").write_text(before)
    tests = f"from lib import {name} as save\n\ndef test_one():\n    {call}\n"
    (tmp_path / "test_items.py").write_text(tests)
    anchors = windows("src/lib/items.py", before, after, {2})
    return position_pairs(tmp_path.resolve(), anchors, limit)


def test_proposed_pair_preserves_only_valid_positional_only_prefix(tmp_path):
    records, clipped, missed = find(
        tmp_path, "src, /, a, b", "src, /, b, a", "assert tuple(save(1, 2, 3))"
    )
    (pair,) = records
    assert pair.probe(0).expression == "tuple(_attest_subject(1, 2, 3))"
    assert pair.probe(1).expression == "tuple(_attest_subject(1, a=2, b=3))"
    assert not clipped and not missed


@pytest.mark.parametrize(
    ("old", "new", "client"),
    [
        ("a, b", "a, c", "save(1, 2)"),
        ("a, b", "b, a", "save(a=2, b=1)"),
        ("a, b=1", "a, c=2, b=1", "save(1)"),
        ("a, b", "b, a, c", "save(1, 2)"),
        ("a, b, *args", "b, a, *args", "save(1,2)"),
        ("a, b", "b, a, **rest", "save(1,2)"),
        ("a, b", "b, a", "save(*[1,2])"),
        ("a, b", "b, a", "save(1, compute())"),
        ("a, b", "b, a", "save(1, 2, b=3)"),
        ("a, b", "b, a", "save = local\n    save(1,2)"),
        ("a, b", "b, a", "save(1,2,**{})"),
        ("a, b, /", "b, a, /", "save(1, 2)"),
        ("a, b, /", "b, a", "save(1, 2)"),
        ("a, b", "a, b", "save(1, 2)"),
    ],
)
def test_only_distinct_rebindable_clients(tmp_path, old, new, client):
    assert not find(tmp_path, old, new, client)[0]


def test_zero_slots_and_unrelated_import(tmp_path):
    assert find(tmp_path, "a, b", "b, a", "save(1, 2)", limit=0) == ([], False, 0)
    assert not find(tmp_path, "a, b", "b, a", "save(1, 2)", name="other")[0]


def test_does_not_read_outside_committed_files(tmp_path: Path):
    base = tmp_path / "tree"
    base.mkdir()
    (tmp_path / "elsewhere").write_text("from mod import export\ndef test_a(): export(1,2)\n")
    (base / "test_alias.py").symlink_to(tmp_path / "elsewhere")
    targets = windows(
        "mod.py", "def export(a,b):\n    return a\n", "def export(b,a):\n    return b\n", {2}
    )
    assert not position_pairs(base, targets, 2)[0]
