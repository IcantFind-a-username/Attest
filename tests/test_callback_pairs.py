"""Private callback selection from committed Python syntax."""

from __future__ import annotations

from pathlib import Path

import pytest

from attest.review.callback_pairs import callback_pairs, callback_sites

BASE = """def _apply(fields, transform=None):
    if transform:
        fields = transform(fields)
    fields = [x for x in fields]
    return fields
"""
HEAD = BASE.replace(
    "    fields = [", "    for value in fields:\n        check(value)\n    fields = ["
)
CLIENT = """import shapes as records
@records.define(frozen=True, transform=lambda secret: tuple(secret))
class Original:
    size: int
"""
SITES = callback_sites("src/shapes/_fields.py", BASE, HEAD, {4, 5})


def test_iterator_is_the_only_difference_and_only_closed_values_are_retained(tmp_path: Path):
    assert len(SITES) == 1 and SITES[0].changed == (4,)
    (tmp_path / "test_case.py").write_text(CLIENT)
    (pair,), limited, unreadable = callback_pairs(tmp_path, SITES)
    assert not limited and unreadable == 0
    assert pair.path == "src/shapes/_fields.py" and pair.symbol == "_apply"
    left, right = pair.probe(0), pair.probe(1)
    assert left.imports == right.imports == "import shapes as _api"
    assert left.setup == right.setup == "class _Sample:\n    size: int"
    assert "frozen=True" in left.expression and "tuple(v0)" in left.expression
    assert right.expression == left.expression.replace("tuple(v0)", "iter(tuple(v0))")
    assert "secret" not in left.expression and "Original" not in left.setup


@pytest.mark.parametrize(
    "old,new",
    [
        ("tuple(secret)", "tuple(other)"),
        ("tuple(secret)", "list(secret, other)"),
        ("tuple(secret)", "custom(secret)"),
        ("tuple(secret)", "secret"),
        ("transform=", "other="),
        ("frozen=True", "frozen=choose()"),
        ("frozen=True", "**options"),
        ("define(", "_define("),
        ("size: int", "size: int = 4"),
        ("size: int", "size: Complex"),
        ("size: int", "size: int\n    def method(self): pass"),
        ("lambda secret", "lambda secret=[]"),
        ("import shapes", "import other"),
        ("class Original:", "class Original(Base):"),
    ],
)
def test_arbitrary_test_operations_are_not_transplanted(tmp_path: Path, old, new):
    (tmp_path / "test_case.py").write_text(CLIENT.replace(old, new))
    assert callback_pairs(tmp_path, SITES) == ([], False, 0)


@pytest.mark.parametrize(
    "source,head,lines",
    [
        (BASE, HEAD, {5}),
        (HEAD, HEAD, {4}),
        (BASE, HEAD.replace("transform(fields)", "list(transform(fields))"), {4}),
        (BASE, HEAD.replace("in fields:", "in values:"), {4}),
        (BASE, HEAD.replace("in fields]", "in others]"), {4}),
        (BASE, HEAD + HEAD, {4}),
        (BASE, "def missing(", {4}),
        ("@dynamic\n" + BASE, HEAD, {4}),
    ],
)
def test_must_have_a_new_callback_consumption_at_the_changed_site(source, head, lines):
    assert not callback_sites("src/shapes/core.py", source, head, lines)


def test_indirect_or_unreadable_test_rejected_and_no_input_executes(tmp_path: Path):
    (tmp_path / "data.py").write_text(CLIENT)
    (tmp_path / "test_link.py").symlink_to(tmp_path / "data.py")
    (tmp_path / "test_bad.py").write_bytes(b"\xff")
    assert callback_pairs(tmp_path, SITES) == ([], False, 2)
    assert not callback_sites("tests/example.py", BASE, HEAD, {4})


def test_callback_scan_obeys_total_read_limit(tmp_path: Path, monkeypatch):
    from attest.review import callback_pairs as cb

    monkeypatch.setattr(cb, "_MAX_TOTAL", len(CLIENT) - 1)
    (tmp_path / "test_case.py").write_text(CLIENT)
    assert cb.callback_pairs(tmp_path, SITES) == ([], True, 0)
