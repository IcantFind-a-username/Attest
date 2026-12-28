"""Literal boundary candidates from prior interface evidence and new index reads."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "corpus"))
from empty_sequence import suggest  # noqa: E402

OLD = "def describe(raw, limit=50):\n    return raw.strip()[:limit]\n"
NEW = """def component(line):
    tokens = line.split()
    return tokens[0]

def describe(raw, limit=50):
    normalized = raw.strip()
    return component(normalized[:limit])
"""


def test_follow_one_helper_to_its_new_index_operation():
    (idea,) = suggest("src/demo/render.py", OLD, NEW, {1, 2, 3, 6, 7})
    assert idea.name == "describe"
    assert idea.line == 7
    assert idea.spec.expression == "_subject('')"
    assert idea.spec.imports == "from demo.render import describe as _subject"
    assert not idea.spec.setup
    assert idea.kind == "helper"


@pytest.mark.parametrize(
    "annotation,literal",
    [("list[int]", "[]"), ("tuple[str, ...]", "()"), ("str", "''"), ("bytes", "b''")],
)
def test_last_element_read(annotation, literal):
    old = f"def read(values: {annotation}):\n    return values[-1:]\n"
    new = old.replace("[-1:]", "[-1]")
    (idea,) = suggest("demo.py", old, new, {2})
    assert (idea.kind, idea.line, idea.spec.expression) == ("direct", 2, f"_subject({literal})")


@pytest.mark.parametrize(
    "old,new,added",
    [
        (OLD, NEW, {7}),
        (OLD, NEW.replace("component(normalized[:limit])", "component('constant')"), {3, 7}),
        (OLD, NEW.replace("tokens[0]", "tokens[:1]"), {3, 7}),
        (OLD, NEW.replace("tokens[0]", "tokens[999]"), {3, 7}),
        (OLD, NEW.replace("limit=50", "limit"), {3, 7}),
        (OLD.replace("limit=50", "limit"), NEW, {3, 7}),
        (OLD.replace(".strip()", ""), NEW, {3, 7}),
        ("@other\n" + OLD, NEW, {3, 7}),
        (OLD, NEW.replace("tokens[0]", "(lambda: tokens[0])()"), {3, 7}),
        (OLD, NEW.replace("return tokens[0]", "tokens[0] = 'other'"), {3, 7}),
        (OLD, NEW.replace("line.split()", "['item']"), {3, 7}),
        (OLD, NEW + "\ndescribe = replacement", {3, 7}),
        (OLD, NEW.replace("normalized = raw.strip()", "normalized = 'other'"), {3, 7}),
        (OLD, "broken(", {1}),
    ],
)
def test_unrelated_or_unusable_edits(old, new, added):
    assert not suggest("demo.py", old, new, added)


def test_read_the_rhs_before_replacing_the_previous_sequence():
    old = "def first(message):\n    return message.strip()\n"
    new = """def first(message):
    pieces = message.split()
    pieces = [pieces[0]] + pieces[1:]
    return pieces
"""
    (idea,) = suggest("demo.py", old, new, {2, 3, 4})
    assert (idea.line, idea.spec.expression) == (3, "_subject('')")
