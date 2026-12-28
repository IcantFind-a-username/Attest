"""All identities are invented. No access to private ledgers."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "corpus"))
from maintenance_pairing import combine, verify  # noqa: E402


def intro(name):
    return dict(lib="example", head=name, base=name + "0", fix=name + "f", parent=name + "p")


def control(name):
    return dict(lib="example", head=name, base=name + "0")


def test_shared_role_at_either_endpoint_and_blocked_controls():
    rows = combine(
        [intro("a"), intro("b"), intro("c")],
        [control("a"), control("b"), control("ok")],
        set(),
        {"a", "b0"},
    )
    assert [r["state"] for r in rows["controls"]] == ["overlap", "overlap", "paired"]
    assert {r["head"]: r["state"] for r in rows["boundaries"]} == {
        "a": "repair_overlap",
        "b": "repair_overlap",
        "c": "paired",
    }
    assert verify(rows) == (1, {"example"})


def test_repeated_states_and_previously_observed_versions():
    rows = combine([dict(intro("a"), parent="a"), intro("b")], [control("u")], {"bp"}, set())
    assert sorted(r["state"] for r in rows["boundaries"]) == ["previous", "reused_endpoint"]
    assert verify(rows) == (0, set())


@pytest.mark.parametrize("field,value", [("lib", "other"), ("base", "a"), ("state", "unused")])
def test_verify_does_not_admit_inconsistent_pair(field, value):
    data = combine([intro("a")], [control("u")], set(), set())
    data["controls"][0][field] = value
    with pytest.raises(ValueError):
        verify(data)


def test_duplicate_control_blocked():
    data = combine([intro("a"), intro("b")], [control("u"), control("v")], set(), set())
    data["boundaries"][0]["control"] = data["boundaries"][1]["control"]
    with pytest.raises(ValueError):
        verify(data)
