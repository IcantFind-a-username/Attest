"""Check lazy iterable comparisons via static plans and synthetic old clients."""

import ast

import pytest

from attest.review.client_pairs import windows
from attest.review.generator_pairs import generator_pairs, supports
from attest.review.probe import hygiene_refusal
from attest.review.usage_traces import usage_traces


def fixture(
    root,
    args="items: Iterable[int]",
    call="list(read([2, 3]))",
    *,
    after=None,
    body="yield from items",
    method="read",
    source=None,
    limit=1,
):
    old = f"def read({args}):\n    {body}\n"
    new = f"def read({after or args}):\n    {body}\n    yield 3\n"
    selected = windows("store.py", old, new, {3})
    (root / "store.py").write_text(old)
    (root / "test_store.py").write_text(
        source or f"from store import {method}\ndef test_example():\n    assert {call} == []\n"
    )
    return generator_pairs(root, selected, limit)


@pytest.mark.parametrize(
    "hint",
    [
        "Iterable[int]",
        "typing.Iterable[int]",
        "collections.abc.Iterable",
        "Iterable[int] | None",
        "None | Iterable[int]",
        "typing.Optional[Iterable[int]]",
        "Optional[Iterable[int]]",
    ],
)
def test_supported_signatures_and_exact_bounded_calls(tmp_path, hint):
    pairs, clipped, errors = fixture(tmp_path, "items: " + hint)
    assert not clipped and not errors
    (p,) = pairs
    assert p.calls == ("read([2, 3])", "read(iter([2, 3]))")
    assert p.changed == (3,) and p.basis == "base_generator"
    for side in (0, 1):
        spec = p.probe(side)
        assert hygiene_refusal(spec) is None
        assert spec.imports.endswith("from itertools import islice as _attest_prefix")
        assert "_value).__name__, str(_value)" in spec.expression
        assert ", 16)), ensure_ascii=True" in spec.expression
        tree = ast.parse(spec.expression, mode="eval")
        assert [n.id for n in ast.walk(tree) if isinstance(n, ast.Name)].count(
            "_attest_subject"
        ) == 1


@pytest.mark.parametrize(
    "hint",
    [
        "list[int]",
        "Sequence[int]",
        "tuple[int]",
        "Iterator[str]",
        "Iterable[int] | str",
        "Maybe[int]",
        "str",
        "Any",
    ],
)
def test_do_not_assume_container_accepts_an_iterator(tmp_path, hint):
    assert fixture(tmp_path, "items: " + hint)[0] == []


@pytest.mark.parametrize(
    "expr",
    [
        "read([])",
        "read([unknown])",
        "read([make()])",
        "read(**kwargs)",
        "other([1])",
        "read(1)",
        "read([2], 2)",
        "tuple(read([1]), 2)",
        "sorted(read([1]))",
        "list(read([1]), key='abc')",
        "read(['0123456789abc'])",
    ],
)
def test_unbound_and_computed_inputs_do_not_enter_the_plan(tmp_path, expr):
    assert not fixture(tmp_path, call=expr)[0]


def test_rebinding_keyword_does_not_modify_other_arguments(tmp_path):
    (pair,), _, _ = fixture(tmp_path, "count, *, items: Iterable[int]", "tuple(read(3, items=[9]))")
    assert pair.calls == ("read(3, items=[9])", "read(3, items=iter([9]))")


def test_both_revisions_must_accept_same_parameter(tmp_path):
    assert not fixture(tmp_path, after="items: Sequence[int]")[0]
    assert not fixture(tmp_path, after="another: Iterable[int]")[0]
    assert not fixture(tmp_path, after="items: Iterable[int], other")[0]


@pytest.mark.parametrize(
    "body",
    [
        "return (i for i in items)",
        "return lambda: (yield 1)",
        "def nested(): yield 2",
        "async def nested(): yield 2",
        "class Nested:\n        def f(self): yield 1",
    ],
)
def test_skip_nested_or_indirect_generators(body):
    source = f"def read(items: Iterable[int]):\n    {body}\n"
    (w,) = windows("store.py", source, source, {2})
    assert not supports(w)


def test_earlier_usage_scanner_keeps_its_original_behavior(tmp_path):
    assert fixture(tmp_path)[0]
    old = (tmp_path / "store.py").read_text()
    (w,) = windows("store.py", old, old, {2})
    assert not usage_traces(tmp_path, [w.target]).calls
    assert usage_traces(tmp_path, [w.target], generator_clients=True).calls


def test_old_client_binds_import_and_ignores_the_expected_answer(tmp_path):
    case = """from store import read as r
def test_example():
    assert list(r([8])) == ['privateAnswer']
    assert tuple(r([3])) == []
"""
    (pair,), _, _ = fixture(tmp_path, source=case, limit=2)
    assert pair.calls[0] == "read([8])"
    assert "privateAnswer" not in str(pair)
    assert not fixture(tmp_path, source=case.replace("test_example()", "test_example(r)"))[0]
    assert not fixture(tmp_path, source=case.replace("from store", "from elsewhere"))[0]


def test_untagged_parameter_and_full_budget(tmp_path):
    assert fixture(tmp_path, "iterable", body="yield from iterable")[0]
    assert not fixture(tmp_path, "items")[0]
    assert fixture(tmp_path, limit=0) == ([], False, 0)


def test_prefix_is_compact_even_for_long_yielded_values(tmp_path):
    (pair,), _, _ = fixture(tmp_path)
    probe = pair.probe(0)
    assert "_attest_checksum" in probe.imports
    assert probe.expression.startswith("_attest_checksum(")
    assert probe.expression.endswith(".hexdigest()")
    assert "ensure_ascii=True" in probe.expression
