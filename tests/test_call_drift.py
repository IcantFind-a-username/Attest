"""Only invoke concrete old spellings affected by a structural signature edit."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "corpus"))
import call_drift as drift  # noqa:E402


def forms(a, b, call):
    fns = [ast.parse("def process(" + s + "): pass").body[0] for s in (a, b)]
    expr = ast.parse("process(" + call + ")", mode="eval").body
    return list(drift.affected(*fns, expr))


def test_old_documented_predicate_is_a_closed_input():
    assert forms(
        "seq, where=None", "seq, filter_by=None", "[1, 5], where=lambda item: item > 2"
    ) == [("original", "rejected", "_subject([1, 5], where=lambda item: item > 2)")]


def test_old_positional_spelling_is_rewritten_only_if_affected():
    assert forms("item, amount=1", "item, count=1", "'a', 2") == [
        ("keyword", "rejected", "_subject(item='a', amount=2)")
    ]


def test_reordered_and_new_required():
    assert forms("a,b", "b,a", "1,2") == [("original", "position", "_subject(1, 2)")]
    assert forms("i", "i, *, fmt", "2")[0][1] == "rejected"


def test_default_only_when_omitted():
    assert not forms("a=2", "a=3", "a=8")
    assert forms("a=2", "a=3", "") == [("original", "default", "_subject()")]
    assert not forms("a", "a,other=None", "1")


@pytest.mark.parametrize(
    "call",
    [
        "unknown",
        "lambda x: first(x)",
        "lambda x: x > limit",
        "lambda x: x.attr",
        "lambda x=1: x > 3",
        "lambda x: x + 3",
        "lambda x: x > 5 > 2",
        "[f()]",
        "*values",
        "**kwargs",
        "range(9999)",
    ],
)
def test_implicit_dependencies_are_excluded(call):
    assert not forms("old_name", "new_name", call)


def test_var_keywords_and_position_only():
    assert not forms("a, b=None", "a, **kw", "1, b=2")
    assert not forms("a, /", "b, /", "5")
    assert not forms("a, /", "b, /", "a=5")
