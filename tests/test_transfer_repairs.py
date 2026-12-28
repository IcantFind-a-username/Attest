"""Synthetic checks for the recovery study's six required repair observations."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "corpus"))
from transfer_repairs import validate  # noqa: E402


def example():
    expected = []
    actual = []
    for side in ("parent", "fix"):
        for i in range(3):
            key = dict(side=side, repeat=i, exception_class="ValueError", receipt="one")
            before = side == "parent"
            expected.append(key)
            actual.append(
                dict(
                    **key,
                    fresh=True,
                    network_blocked=True,
                    code=int(before),
                    node="test_repro.py::test_attest_replay",
                    outcome="reproduced" if before else "not_reproduced",
                    exception="ValueError" if before else "",
                )
            )
    return actual, expected


@pytest.mark.parametrize(
    "index,field,value",
    [
        (0, "exception", "TypeError"),
        (1, "fresh", False),
        (2, "node", "other"),
        (3, "network_blocked", False),
        (4, "code", False),
        (5, "outcome", "reproduced"),
    ],
)
def test_different_failure_or_incomplete_verification_is_not_a_match(index, field, value):
    rows, expected = example()
    assert validate(rows, expected)
    rows[index][field] = value
    assert not validate(rows, expected)


def test_no_credit_for_incomplete_order_or_reused_observation():
    rows, expected = example()
    with pytest.raises(ValueError, match="complete"):
        validate(rows[:-1], expected)
    with pytest.raises(ValueError, match="different"):
        validate(rows[0:1] + rows[:1] + rows[2:], expected)
    rows[3]["receipt"] = "other"
    with pytest.raises(ValueError, match="different"):
        validate(rows, expected)
