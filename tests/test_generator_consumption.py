"""Controller checks on invented input, without loading any subject module."""

import ast
import sys
from pathlib import Path

import pytest

from attest.review.probe import ProbeSpec

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "corpus"))
from generator_consumption import consume  # noqa: E402


def trial(text, spec=None, package=None):
    source = spec or ProbeSpec(
        "from fruit.basket import items as _subject", "", "_subject(['apple'], count=2)"
    )
    return consume("src/fruit/basket.py", text, source, package)


@pytest.mark.parametrize(
    "text",
    [
        "def items(values, count):\n for x in values: yield x",
        "def items(values, count):\n yield from values",
    ],
)
def test_single_bounded_consumer(text):
    probe = trial(text)
    tree = ast.parse(probe.expression, mode="eval")
    assert ast.unparse(tree) == "tuple(_attest_prefix(_subject(['apple'], count=2), 16))"
    assert probe.imports.endswith("from itertools import islice as _attest_prefix")
    assert not probe.setup


@pytest.mark.parametrize(
    "text",
    [
        "def items(): return (n for n in ())",
        "def items(): return lambda: (yield 1)",
        "def items():\n def inner(): yield 1\n return inner()",
        "def items():\n class Scope:\n  def inner(self): yield 1",
        "def items():\n async def inner(): yield 1",
        "async def items(): yield 1",
        "def items(): yield 1\ndef items(): yield 2",
        "@decorate\ndef items(): yield 1",
        "def items(:",
        "def other(): yield 1",
    ],
)
def test_not_a_direct_sync_generator(text):
    assert trial(text) is None


@pytest.mark.parametrize(
    "expr",
    [
        "_subject().read()",
        "_subject(other())",
        "_subject(*[1])",
        "other(1)",
        "_subject(**{})",
        "list(_subject([]))",
        "_subject('a  b')",
    ],
)
def test_refuse_unbound_or_changed_input(expr):
    assert (
        trial(
            "def items(): yield 1",
            ProbeSpec("from fruit.basket import items as _subject", "", expr),
        )
        is None
    )


def test_requires_matching_import_and_simple_reexport():
    text = "def items(xs): yield from xs"
    spec = ProbeSpec("from fruit import items as _subject", "", "_subject([1])")
    assert trial(text, spec) is None
    assert trial(text, spec, "from .another import items") is None
    assert trial(text, spec, "from .basket import items")
    assert (
        trial(
            text, ProbeSpec(spec.imports, "xs = []", spec.expression), "from .basket import items"
        )
        is None
    )
    assert (
        trial(
            text,
            ProbeSpec(
                "from fruit.basket import items as _subject\nimport math", "", spec.expression
            ),
        )
        is None
    )
