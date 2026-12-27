"""Which relationships can the committed diff supply without guessing an API?"""

from __future__ import annotations

import pytest

from attest.review.relations import pairs_for_change


def pairs(base: str, head: str, path: str = "src/proj/calc.py"):
    return pairs_for_change(path, base, head, {2})


def test_plan_uses_only_the_changed_function_and_both_signatures() -> None:
    before = (
        "def number(x: float | int, y=3):\n    return x + y\n"
        "def untouched(x: int | float):\n    return x\n"
    )
    after = before.replace("+ y", "- y")
    (pair,) = pairs(before, after)
    assert pair.module == "proj.calc"
    assert pair.symbol == "number"
    assert pair.calls == ("number(1)", "number(1.0)")
    assert pair.changed == (2,)
    assert not pairs(before, after.replace("float | int", "int"))
    assert not pairs("", after)


@pytest.mark.parametrize(
    ("annotation", "calls"),
    [
        ('"typing.Union[int, float]"', ("f(1)", "f(1.0)")),
        ("list[int] | tuple[int, ...]", ("f([1, 2])", "f((1, 2))")),
        ("bytes | bytearray", ("f(b'a')", "f(bytearray(b'a'))")),
    ],
)
def test_builtin_pairs_are_literal_and_repeatable(annotation: str, calls: tuple[str, str]) -> None:
    source = f"def f(x: {annotation}):\n    return 1\n"
    (pair,) = pairs(source, source.replace("return 1", "return 2"))
    assert pair.calls == calls


@pytest.mark.parametrize(
    "source",
    [
        "def f(x: int | float, y):\n    return 1",
        "def f(x: int | float, *, y):\n    return 1",
        "def f(x: int | float):\n    yield 1",
        "async def f(x: int | float):\n    return 1",
        "def f(x: int | float):\n    return 1\ndef f(x): pass",
        "def f(x: int | float):\n    return 1\nf = other",
        "def f(x: bool | int):\n    return 1",
        "def f(x: list[str] | tuple[int, ...]):\n    return 1",
        "def f(x: eval('float') | int):\n    return 1",
        "def f(x: int | float):\n    return (",
    ],
)
def test_no_guesses_about_unsupported_calls(source: str) -> None:
    assert not pairs(source, source.replace("return 1", "return 2"))


@pytest.mark.parametrize(
    "path",
    [
        "test_lib.py",
        "tests/f.py",
        "src/../oops.py",
        "pkg/bad;print(2).py",
        "pkg/return.py",
        "build/lib/example.py",
        "src/xyz.pyi",
        "src/evil\nname.py",
    ],
)
def test_no_generated_import_from_a_nonmodule_path(path: str) -> None:
    source = "def f(x: int | float):\n    return 1"
    assert not pairs(source, source.replace("return 1", "return 2"), path)


@pytest.mark.parametrize(
    ("annotation", "family"),
    [
        ("float", "number"),
        ("typing.Sequence[int]", "sequence"),
        ("Sequence[int]", "sequence"),
        ("collections.abc.Iterable[int]", "sequence"),
    ],
)
def test_families_also_cover_compatible_annotated_parameters(annotation, family) -> None:
    source = f"def consume(x: {annotation}):\n    return 1\n"
    (pair,) = pairs(source, source.replace("return 1", "return 2"))
    assert pair.family == family


def test_one_malformed_forward_annotation_does_not_hide_the_next_definition() -> None:
    before = "def malformed(x: 'bad['):\n    return 0\ndef good(x: int | float):\n    return 1\n"
    (pair,) = pairs_for_change("a.py", before, before.replace("return", "return 2 +"), {2, 4})
    assert pair.symbol == "good"


@pytest.mark.parametrize(
    ("operation", "family", "calls"),
    [
        ("arg.strip()", "strip", ("f('a')", "f(' a ')")),
        ("arg.lower()", "lower", ("f('a')", "f('A')")),
        ("arg.casefold()", "casefold", ("f('a')", "f('A')")),
        ("arg.splitlines()", "splitlines", ("f('a')", "f('a\\n')")),
        ("float(arg)", "number", ("f(1)", "f(1.0)")),
        ("tuple(arg)", "sequence", ("f([1, 2])", "f((1, 2))")),
        ("bytes(arg)", "buffer", ("f(b'a')", "f(bytearray(b'a'))")),
    ],
)
def test_base_operations_supply_pairs_even_when_removed_at_head(operation, family, calls) -> None:
    before = f"def f(arg):\n    return {operation}"
    (pair,) = pairs(before, "def f(arg):\n    return arg")
    assert pair.family == family and pair.calls == calls
    assert pair.basis == "base_operation"


@pytest.mark.parametrize(
    "body",
    [
        "return other.strip()",
        "return arg.strip('x')",
        "return 'hi'.lower()",
        "return 'hi'",
        "return lambda arg: arg.strip()",
        "return unrelated.float(arg)",
        "return [arg.strip() for arg in ['a']]",
        "def nested(arg): return arg.lower()",
    ],
)
def test_do_not_infer_from_other_receivers_nested_scopes_or_head(body) -> None:
    assert not pairs(f"def f(arg):\n    {body}", "def f(arg):\n    return arg.strip()")


def test_do_not_treat_bytes_as_text_or_ignore_a_required_parameter() -> None:
    for signature in ("arg: bytes", "arg, extra", "arg, *, extra"):
        before = f"def f({signature}):\n    return arg.strip()"
        assert not pairs(before, before.replace("arg.strip()", "arg"))


@pytest.mark.parametrize("hint", ["Sequence[str]", "list[str] | tuple[str, ...]"])
def test_text_sequence_pair_uses_text_on_both_arms(hint: str) -> None:
    source = f"def join(xs: {hint}):\n    return ''.join(xs)"
    (pair,) = pairs(source, source.replace("''", "'/'"))
    assert pair.calls == ("join(['a', 'b'])", "join(('a', 'b'))")
