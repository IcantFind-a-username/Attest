"""Derive pairs only from closed, bounded base examples and existing iterable operations."""

from __future__ import annotations

import pytest

from attest.review.relations import pairs_for_change


def plan(before: str, after: str | None = None):
    changed = after or before.replace("return sum", "return len")
    return pairs_for_change("src/series/core.py", before, changed, set(range(2, 30)))


def test_example_keeps_other_inputs_and_changes_only_one_argument() -> None:
    source = '''def locate(key, items, *others, scale=1):
    """
    >>> locate(7, [3, 7], range(2, 5), scale=4)
    28
    """
    return sum(items)
'''
    (pair,) = plan(source)
    assert pair.basis == "base_example"
    assert pair.family == "iterator"
    assert pair.calls == (
        "locate(7, [3, 7], range(2, 5), scale=4)",
        "locate(7, iter([3, 7]), range(2, 5), scale=4)",
    )
    assert pair.probe(1).expression == "_attest_subject(7, iter([3, 7]), range(2, 5), scale=4)"


def test_reused_variadic_inputs_get_distinct_singleton_pools() -> None:
    before = """def groups(*sources, times=1):
    cached = list(map(tuple, sources)) * times
    return [part[0] for part in cached]
"""
    after = before.replace("list(map(tuple, sources)) * times", "list(map(tuple, sources * times))")
    (pair,) = plan(before, after)
    assert pair.calls == (
        "groups([1], [2], times=2)",
        "groups(iter([1]), [2], times=2)",
    )
    assert pair.basis == "base_repetition"


@pytest.mark.parametrize(
    "expr",
    [
        "f(__import__('os').getcwd(), [1])",
        "f([1], **options)",
        "f([1], *items)",
        "f([x for x in [1]])",
        "f(range(100000))",
        "f(range(2, 3, 0))",
        "f([1]) or g()",
        "f([1]); g()",
        "other([1])",
        "f([])",
        "f([1]) # doctest: +SKIP",
        "f([1], q=2, q=3)",
        "f([1], x=3)",
        "f([1], file=open('x'))",
    ],
)
def test_refuse_nonclosed_or_invalid_inputs(expr: str) -> None:
    source = f'def f(x, q=1):\n    """>>> {expr}"""\n    return sum(x)\n'
    assert not plan(source)


def test_do_not_infer_from_head_examples_or_incompatible_signatures() -> None:
    old = 'def f(x):\n    """>>> f([1, 2])"""\n    return sum(x)'
    assert not plan(old, old.replace("f(x)", "f(x, *, mode)"))
    assert not plan(old.replace(">>>", "xxx"), old)
    assert not plan(old.replace("f(x)", "f(x: list[int])"))
    assert not plan("@decorator\n" + old)
    assert not plan(old.replace("return", "yield"))


def test_keyword_only_and_positional_only_arguments() -> None:
    old = 'def f(x, /, *, items):\n    """>>> f(2, items=(4, 5))"""\n    return sum(items)'
    (pair,) = plan(old)
    assert pair.calls[1] == "f(2, items=iter((4, 5)))"
    assert not plan(old.replace("f(2,", "f(x=2,"))


def test_do_not_reuse_variable_elements_or_commands() -> None:
    before = """def f(*sources, count=1):
    return list(map(tuple, sources)) * count
"""
    for old in [
        before.replace("tuple", "callback"),
        before.replace("count=1", "count=0"),
        before.replace("* count", "* 2"),
        before.replace("map(tuple, sources)", "map(tuple, other)"),
    ]:
        assert not plan(old, old)
