"""Private history controller invariants on synthetic identifiers."""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "corpus"))
from history_pairing import pair  # noqa: E402


def boundary(head, fix, lib="lib", parent=None, base=None):
    return dict(lib=lib, head=head, base=base or head + "0", fix=fix, parent=parent or fix + "0")


def control(head, lib="lib"):
    return dict(lib=lib, head=head, base=head + "0")


def test_never_reuse_shared_roles_or_previous_exposures_even_for_unpaired_sources():
    changes = [
        boundary("intro", "fix", parent="intro"),
        boundary("previous", "historical"),
        boundary("double", "conflict"),
        boundary("missing", "c", lib="other"),
    ]
    controls = [
        control(t) for t in ["previous", "historical", "conflict", "unknown", "ok", "extra"]
    ]
    report = pair(changes, controls, {"previous0"}, {"double"}, {"unknown0"})
    assert {r["head"]: r["state"] for r in report["boundaries"]} == {
        "intro": "paired",
        "previous": "previous",
        "double": "also_repair",
        "missing": "without_control",
    }
    assert [r["control"] for r in report["boundaries"] if "control" in r] == ["ok"]
    assert [r["state"] for r in report["controls"]] == [
        "previous",
        "overlap",
        "overlap",
        "overlap",
        "paired",
        "unused",
    ]


def test_same_introduction_and_cross_role_conflicts_are_counted_once():
    rows = [boundary("a", "b"), boundary("a", "c"), boundary("d", "e", parent="a0")]
    choices = [control("one"), control("two")]
    results = pair(rows, choices, set(), set(), set())
    assert results == pair(rows[::-1], choices, set(), set(), set())
    assert Counter(r["state"] for r in results["boundaries"]) == {
        "paired": 1,
        "shared_version": 1,
        "duplicate": 1,
    }


def test_ordering_does_not_replace_an_eligible_duplicate_with_an_exposed_repair():
    rows = [boundary("a", "b"), boundary("a", "c")]
    results = pair(rows, [control("candidate")], {"b"}, set(), set())
    assert {r["fix"]: r["state"] for r in results["boundaries"]} == {"b": "previous", "c": "paired"}


def test_repeated_control_endpoint_is_rejected():
    with pytest.raises(ValueError, match="disjoint"):
        pair([], [control("a"), control("a0", lib="other")], set(), set(), set())
