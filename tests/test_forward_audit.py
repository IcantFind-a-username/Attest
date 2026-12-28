"""Retain abstentions and separate scoring labels from real reviewer outputs."""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "corpus"))

from forward_oracles import same_node  # noqa: E402
from forward_replay import cohort  # noqa: E402
from forward_score import category, edge_audit, summarize  # noqa: E402


def test_distinct_changes_not_repairs() -> None:
    groups = cohort()
    assert Counter(groups.values()) == {"boundary": 11, "repair": 13}
    assert len({p.head for p, g in groups.items() if g == "boundary"}) == 11
    assert not set(groups) & set(cohort("survival"))
    assert len(cohort("survival")) == 68


@pytest.mark.parametrize(
    ("side", "bad"),
    [
        ("base", {"call": "failed"}),
        ("parent", {"setup": "failed"}),
        ("head", {"call": "skipped"}),
        ("head", {"invalid": True}),
        ("fix", {"teardown": "failed"}),
    ],
)
def test_same_upstream_test_must_discriminate_both_edges(side: str, bad: dict) -> None:
    trace = {
        k: {
            "local": True,
            "exit": int(k in {"head", "parent"}),
            "rows": {
                "case": {
                    "setup": "passed",
                    "teardown": "passed",
                    "call": "failed" if k in {"head", "parent"} else "passed",
                }
            },
        }
        for k in ("base", "head", "parent", "fix")
    }
    assert same_node(trace, "case")
    trace[side]["rows"]["case"].update(bad)
    assert not same_node(trace, "case")


def test_installed_library_never_establishes_the_reference() -> None:
    trace = {
        k: {
            "local": k != "fix",
            "exit": int(k in {"head", "parent"}),
            "rows": {
                "n": {
                    "setup": "passed",
                    "teardown": "passed",
                    "call": "failed" if k in {"head", "parent"} else "passed",
                }
            },
        }
        for k in ("base", "head", "parent", "fix")
    }
    assert not same_node(trace, "n")


def test_silence_and_unadjudicated_receipts_neither_establish_precision() -> None:
    empty = {
        "library": "example",
        "calls": 0,
        "results": {},
        "single_hunk_supported": False,
        "relation_pairs": 0,
        "relation_lost": 0,
    }
    silent = {**empty, "calls": 2, "results": {"unusable_base": 1, "warning": 1}}
    report = summarize([silent, empty])
    assert (report["edges"], report["with_calls"], report["receipts"]) == (2, 1, 0)
    assert report["precision"] is None and report["precision_status"] == "no_alerts"
    accepted = {**empty, "calls": 1, "results": {"accepted": 1}}
    report = summarize([silent, empty, accepted])
    assert report["receipts"] == 1 and report["edges"] == 3
    assert report["precision"] is None
    assert report["precision_status"] == "requires_independent_adjudication"
    with pytest.raises(ValueError, match="missing observation"):
        summarize([{**accepted, "calls": 0}, {**silent, "calls": 3}])


def test_missing_evidence_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unclassified"):
        category({"certification": "not_attempted", "reason": "unknown"})
    (tmp_path / "plan.jsonl").write_text("{}\n")
    with pytest.raises(ValueError, match="changed study plan"):
        edge_audit("transfer", tmp_path)
