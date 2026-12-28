"""Frozen client proposals supply calls only. The original evidence rules still decide."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "corpus"))

from client_replay import Change, Proposal, plan_calls  # noqa: E402

from attest.review.probe import ProbeRefused, ProbeSpec  # noqa: E402


def proposal(symbol: str, *, source: str = "client", setup: str = "") -> Proposal:
    return Proposal(
        "src/shop.py", symbol, source, "default", ProbeSpec("import shop", setup, "shop.total()")
    )


def test_call_plan_matches_symbols_and_shares_one_execution_for_identical_inputs() -> None:
    change = Change("src/shop.py", 7, ("total",))
    calls = plan_calls(
        change,
        [proposal("total"), proposal("total", source="A"), proposal("unrelated")],
        {"shop"},
    )
    assert [(call.spec.expression, call.sources) for call in calls] == [
        ("shop.total()", ("client", "A"))
    ]
    assert not plan_calls(Change("other/shop.py", 7, ("total",)), [proposal("total")], {"shop"})


def test_a_stored_call_does_not_bypass_the_probe_hygiene_check() -> None:
    change = Change("src/shop.py", 7, ("total",))
    with pytest.raises(ProbeRefused, match="monkeypatch"):
        plan_calls(change, [proposal("total", setup="monkeypatch.setattr(shop, 'x', 1)")], {"shop"})


def test_an_unseen_project_can_plan_a_client_from_an_ordinary_git_diff(tmp_path: Path) -> None:
    import json
    import subprocess

    from client_replay import plan_local

    def git(*args: str) -> None:
        subprocess.run(
            [
                "git",
                "-C",
                str(tmp_path),
                "-c",
                "user.email=test@attest.invalid",
                "-c",
                "user.name=Test",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            check=True,
        )

    git("init", "-q")
    for predicate in ("if not items: return 0", ""):
        (tmp_path / "shop.py").write_text(
            f"def total(items):\n    {predicate}\n    return items[0]\n"
        )
        git("add", "shop.py")
        git("commit", "-qm", "revision")
    path = tmp_path / "calls.jsonl"
    path.write_text(
        json.dumps(
            {
                "path": "shop.py",
                "symbol": "total",
                "environment": "default",
                "call": {"imports": "import shop", "setup": "", "expression": "shop.total([])"},
            }
        )
    )
    job = plan_local(tmp_path, "HEAD^", path)
    assert job["change"]["path"] == "shop.py"
    assert [c["spec"]["expression"] for c in job["calls"]] == ["shop.total([])"]
    assert not any("answer" in call for call in job["calls"])


def test_score_refuses_omitted_repeated_or_foreign_trials() -> None:
    from client_score import index_trials

    plan = [{"unit": "p", "calls": [{}, {}]}]
    first = {"unit": "p", "index": 0, "plan": "one"}
    second = dict(first, index=1)
    assert len(index_trials(plan, [first, second], "one")) == 2
    for broken in ([first], [first, first, second], [first, dict(second, plan="other")]):
        with pytest.raises(ValueError):
            index_trials(plan, broken, "one")


def test_whitespace_controls_cannot_change_a_literal() -> None:
    from client_controls import neutral_source

    assert neutral_source("x = 2\n", 1) == "x = 2 \n"
    with pytest.raises(ValueError, match="change syntax"):
        neutral_source('x = """a\nb"""\n', 1)


def test_negative_controls_cannot_hide_a_receipt_on_disk(tmp_path: Path) -> None:
    from client_score import check_bundle_inventory

    evidence = tmp_path / "lib/.attest/evidence/task/finding"
    evidence.mkdir(parents=True)
    (evidence / "manifest.json").write_text("{}")
    with pytest.raises(ValueError, match="bundle inventory"):
        check_bundle_inventory(
            tmp_path, [{"certification": "not_attempted", "receipt": None, "bundle": ""}]
        )
