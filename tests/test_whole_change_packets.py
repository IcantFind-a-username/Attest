"""Synthetic plain files. Never open a real candidate in this test."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "corpus"))
from whole_change_packets import packet, verify, write_drafts  # noqa: E402


def example(tmp_path):
    root = tmp_path / "packets"
    rows = [("private-top", b"data one"), ("private-low", b"data two")]
    write_drafts(root, rows, b"common")
    return root, rows


def test_blind_ids_are_separate_and_both_inventories_complete(tmp_path):
    root, rows = example(tmp_path)
    assert verify(root, rows, b"common")["changes"] == 2
    names = set()
    for role in ["a", "b"]:
        view = root / role
        ids = json.loads((view / "order.json").read_bytes())
        assert not names.intersection(ids)
        names.update(ids)
        assert {(view / ident).read_bytes() for ident in ids} == {r[1] for r in rows}
        assert not any(b"private-" in p.read_bytes() for p in view.iterdir())


@pytest.mark.parametrize(
    "mutation",
    ["delete", "swap", "extra", "rubric", "reuse", "indirect", "row", "order", "changed_input"],
)
def test_unexpected_review_material_fails_closed(tmp_path, mutation):
    root, rows = example(tmp_path)
    view = root / "a"
    ids = json.loads((view / "order.json").read_bytes())
    first, second = [view / i for i in ids]
    if mutation == "delete":
        first.unlink()
    elif mutation == "swap":
        first.write_bytes(second.read_bytes())
    elif mutation == "extra":
        (view / "role").write_text("candidate")
    elif mutation == "rubric":
        (view / "rubric.md").write_text("changed rubric")
    elif mutation == "reuse":
        (view / "order.json").write_text(json.dumps(ids[:1] * 2))
    elif mutation == "indirect":
        twin = tmp_path / "copy"
        first.rename(twin)
        first.symlink_to(twin)
    elif mutation == "order":
        (view / "order.json").write_text(json.dumps(ids[::-1]))
    elif mutation == "row":
        rows.pop()
    elif mutation == "changed_input":
        rows[0] = ("private-top", b"edited")
    with pytest.raises(ValueError):
        verify(root, rows, b"common")


def test_binary_or_non_utf8_is_not_treated_as_fully_reviewable():
    assert not json.loads(packet(b"Binary files a and b differ\n"))["complete_text"]
    assert not json.loads(packet(b"+invalid \xff"))["complete_text"]
    assert json.loads(packet(b"diff --git a/x b/x\n+a"))["complete_text"]


def test_no_empty_or_duplicate_input(tmp_path):
    for rows in ([], [("a", b"x"), ("a", b"y")], [("a", b"x"), ("b", b"x")]):
        with pytest.raises(ValueError):
            write_drafts(tmp_path / "packets", rows, b"common")
