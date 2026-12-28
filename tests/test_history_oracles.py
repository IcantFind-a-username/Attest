"""Guard independent test selection, exact identities and accepted transitions."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "corpus"))
import history_oracles as h  # noqa:E402
from maintenance_nodes import affected  # noqa:E402

NODE = "tests/test_a.py::test_amount[1]"


def test_decorator_and_deletion_coordinates():
    data = (
        b"class TestThings:\n    @suite(3)\n    def test_values(self): pass\n"
        b"    def test_more(self): pass\n"
    )
    assert affected("test_a.py", data, b"@@ -2 +2 @@\n@@ -5 +4,0 @@\n") == [
        "test_a.py::TestThings::test_values"
    ]


def result(outcome, node=NODE):
    return dict(
        local=True,
        exit=int(outcome == "failed"),
        rows={node: dict(setup="passed", call=outcome, teardown="passed")},
    )


def identify(monkeypatch, record):
    job = dict(head="fix", base="parent", selected=[NODE.rpartition("[")[0]])
    monkeypatch.setattr(h.src, "edits", lambda *_: [("middle", "new"), ("old", "intro")])
    return h.search(job, {}, record.__getitem__)


@pytest.fixture
def records():
    return {
        name: result("passed" if name in ("old", "fix") else "failed")
        for name in ("old", "intro", "middle", "parent", "fix")
    }


def test_immediate_transition_must_be_observed(monkeypatch, records):
    assert identify(monkeypatch, records) == dict(
        reason="boundary", candidates=1, node=NODE, base="old", head="intro"
    )
    records["intro"] = result("passed")
    assert identify(monkeypatch, records)["reason"] == "no_adjacent"


@pytest.mark.parametrize(
    "defect", ["wrong_node", "not_local", "skipped", "teardown", "xfail", "exit"]
)
def test_unrelated_or_unusable_failure_is_never_truth(monkeypatch, records, defect):
    parent = records["parent"]
    if defect == "wrong_node":
        records["parent"] = result("failed", NODE.replace("[1]", "[2]"))
    elif defect == "not_local":
        parent["local"] = False
    elif defect == "skipped":
        parent["rows"][NODE]["call"] = "skipped"
    elif defect == "teardown":
        parent["rows"][NODE]["teardown"] = "failed"
    elif defect == "xfail":
        parent["rows"][NODE]["invalid"] = True
    else:
        parent["exit"] = 4
    assert identify(monkeypatch, records)["reason"] == "no_node"
