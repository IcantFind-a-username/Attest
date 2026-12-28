"""Old clients are inputs only. No test import, evaluation or copied assertion."""

from __future__ import annotations

from pathlib import Path

import pytest

from attest.review.usage_traces import Target, usage_traces

BASE = """
class _Base:
    @property
    def size(self):
        return 1

class Box(_Base):
    def __init__(self, label):
        self.label = label

    def get(self, idx=0):
        return self.label[idx]

def find(values, key=None):
    return next(x for x in values if x == key)
"""


def plan(tmp_path: Path, source: str, *names: str):
    home = tmp_path / "src/fixture"
    home.mkdir(parents=True, exist_ok=True)
    (home / "ops.py").write_text(BASE)
    (tmp_path / "test_old.py").write_text(source)
    target = Target("src/fixture/ops.py", 8, names)
    return usage_traces(tmp_path, [target])


def test_parametrized_property_and_inherited_owner(tmp_path: Path) -> None:
    test = """from fixture.ops import Box as B
import pytest
@pytest.mark.parametrize('word,answer', [('cat', 938), ('fox', 972)])
def test_small(word, answer):
    box = B(word)
    assert box.size == answer
"""
    a = plan(tmp_path, test, "_Base", "size")
    b = plan(tmp_path, test.replace("938", "123"), "_Base", "size")
    assert a == b
    assert [p.spec.expression for p in a.calls] == ["_subject('cat').size", "_subject('fox').size"]
    assert all(p.spec.imports == "from fixture.ops import Box as _subject" for p in a.calls)
    assert all(p.source == "base_property" for p in a.calls)


def test_existing_receiver_keyword_and_closed_values(tmp_path: Path) -> None:
    out = plan(
        tmp_path,
        """import fixture.ops as api
def test_small():
    box = api.Box("cat")
    assert box.get(idx=1) == "a"
""",
        "Box",
        "get",
    )
    (one,) = out.calls
    assert one.spec.expression == "_subject('cat').get(idx=1)"
    assert one.spec.setup == ""
    assert one.source == "base_method"


def test_probe_reads_the_remaining_input_after_the_call(tmp_path: Path) -> None:
    out = plan(
        tmp_path,
        """from fixture.ops import find
def test_small():
    assert find([1,2,3], key=2) == 2
""",
        "find",
    )
    assert {c.spec.expression for c in out.calls} == {
        "_subject([1, 2, 3], key=2)",
        "(_subject(_items, key=2), list(_items))",
    }
    variant = next(c for c in out.calls if c.source == "base_remainder")
    assert variant.spec.setup == "_items = iter([1, 2, 3])"


@pytest.mark.parametrize(
    "case",
    [
        "other.find([1, 2])",
        "find(open('test'))",
        "find([x for x in xs])",
        "find(['x'] * 999999)",
        "find(**kw)",
        "find([1], key='x' * 1000)",
        "find([1], key='a  b')",
        "find([1], key=__import__('pkg'))",
        "find(list(range(1000000)))",
        "find([1], key=key)",
        "find([1], key=1, key=1)",
        "find([1], key=1e999)",
    ],
)
def test_no_opaque_or_unbounded_expressions(tmp_path: Path, case: str) -> None:
    out = plan(
        tmp_path, f"from fixture.ops import find\ndef test_x():\n    assert {case}\n", "find"
    )
    assert not out.calls


def test_no_reuse_across_reassignment_or_dynamic_mutation(tmp_path: Path) -> None:
    for operation in ("box = unknown()", "box.reset()", "if flag: box = unknown()"):
        out = plan(
            tmp_path,
            f"""from fixture.ops import Box
def test_x():
    box = Box('yes')
    {operation}
    assert box.size == 1
""",
            "_Base",
            "size",
        )
        assert not out.calls


def test_unrelated_module_and_nested_scope_are_not_replayed(tmp_path: Path) -> None:
    out = plan(
        tmp_path,
        """from unrelated import Box
def test_x():
    def inner():
        assert Box("cat").get(1)
    assert Box("cat").get(1)
""",
        "Box",
        "get",
    )
    assert not out.calls


def test_plan_is_bounded_and_reports_clipping(tmp_path: Path) -> None:
    test = """from fixture.ops import Box
def test_x():
""" + "".join(f"    assert Box('item{i}').get()\n" for i in range(12))
    out = plan(tmp_path, test, "Box", "get")
    assert len(out.calls) == 6
    assert out.clipped
    assert len(set(out.calls)) == 6
    assert plan(tmp_path, test, "Box", "get") == out


def test_package_import_requires_matching_export_and_uses_client_path(tmp_path: Path) -> None:
    test = """import fixture as api
def test_me():
    assert api.find([1, 2, 3])
"""
    assert not plan(tmp_path, test, "find").calls
    module = tmp_path / "src/fixture/ops.py"
    package = module.with_name("__init__.py")
    package.write_text("from .ops import *")
    assert not plan(tmp_path, test, "find").calls
    module.write_text(BASE + "\n__all__ = ['find']")
    calls = usage_traces(tmp_path, [Target("src/fixture/ops.py", 12, ("find",))]).calls
    assert calls and all(p.spec.imports == "from fixture import find as _subject" for p in calls)
    package.write_text("from .ops import find")
    assert plan(tmp_path, test, "find").calls


def test_parametrize_tuple_and_suffix_can_expose_overconsumption(tmp_path: Path) -> None:
    out = plan(
        tmp_path,
        """from fixture.ops import find
@pytest.mark.parametrize(("values", "answer"), [([0, 1, 2], 1)])
def test_it(values, answer):
    assert find(values, key=1) == answer
""",
        "find",
    )
    assert [u.spec.setup for u in out.calls if u.source == "repeat_remainder"] == [
        "_items = iter([0, 1, 2] * 2)"
    ]


def test_no_target_escape_or_external_test_symlinks(tmp_path: Path) -> None:
    src = "from fixture.ops import find\ndef test_it(): assert find([1,2])"
    assert plan(tmp_path, src, "find").calls
    (tmp_path / "test_old.py").rename(tmp_path / "old.py")
    (tmp_path / "test_old.py").symlink_to(tmp_path / "old.py")
    out = usage_traces(
        tmp_path,
        [Target("src/fixture/ops.py", 12, ("find",)), Target("../outside.py", 1, ("find",))],
    )
    assert not out.calls and out.unreadable == 1


def test_constructor_parameters_are_bound_at_construction(tmp_path: Path) -> None:
    out = plan(
        tmp_path,
        """from fixture.ops import Box
def test_x():
    name = 'cat'
    box = Box(name)
    name = 'dog'
    assert box.size == 1
""",
        "_Base",
        "size",
    )
    assert [p.spec.expression for p in out.calls] == ["_subject('cat').size"]


def test_unbound_fixture_cannot_be_retroactively_resolved(tmp_path: Path) -> None:
    out = plan(
        tmp_path,
        """from fixture.ops import Box
def test_x(name):
    box = Box(name)
    name = 'dog'
    assert box.size == 1
""",
        "_Base",
        "size",
    )
    assert not out.calls
