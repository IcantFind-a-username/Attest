import ast
import sys
from pathlib import Path

import pytest

from attest.review.probe import ProbeSpec

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "corpus"))
from generator_values import render  # noqa: E402


def test_read_each_yield_once_and_keep_its_type():
    expr = "tuple(_attest_prefix(_subject(['x']), 16))"
    probe = render(
        ProbeSpec(
            "from items import f as _subject\nfrom itertools import islice as _attest_prefix",
            "",
            expr,
        )
    )
    assert (
        probe.expression == "tuple((type(_value).__name__, str(_value)) for _value in "
        "_attest_prefix(_subject(['x']), 16))"
    )
    names = [n.id for n in ast.walk(ast.parse(probe.expression)) if isinstance(n, ast.Name)]
    assert names.count("_subject") == 1


@pytest.mark.parametrize(
    "expr",
    [
        "tuple(_subject([1]))",
        "tuple(_attest_prefix(_subject([1]), 17))",
        "tuple(_attest_prefix(_subject([1]), 16), 1)",
    ],
)
def test_only_transform_exact_registered_consumer(expr):
    with pytest.raises(ValueError):
        render(ProbeSpec("from items import f as _subject", "", expr))
