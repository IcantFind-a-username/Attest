"""Old client selection does not import callers or reuse their assertions."""

from __future__ import annotations

from pathlib import Path

import pytest

from attest.review.client_pairs import from_clients, windows
from attest.review.relations import pairs_for_change

OLD = "def merge(prefix, data, *, step):\n    return prefix + str(sum(data))\n"
NEW = OLD.replace("sum(data)", "len(data)")
CASE = """from lib import merge as subject
def test_read():
    assert subject('private', [1, 2, 3], step=2) == 'answer'
"""


def client(tmp_path: Path, old=OLD, current=NEW, case=CASE):
    (tmp_path / "lib.py").write_text(old)
    (tmp_path / "test_prior.py").write_text(case)
    changes = windows("lib.py", old, current, {2})
    return from_clients(tmp_path, changes, [])


def test_nonleading_sequence_is_transformed_once(tmp_path: Path):
    pairs, clipped, unreadable = client(tmp_path)
    assert (clipped, unreadable) == (False, 0)
    (pair,) = pairs
    assert pair.calls == (
        "merge('private', [1, 2, 3], step=2)",
        "merge('private', iter([1, 2, 3]), step=2)",
    )
    assert pair.changed == (2,)
    assert pair.probe(1).imports == "from lib import merge as _attest_subject"
    assert "answer" not in str(pair)
    assert client(tmp_path, case=CASE.replace("answer", "unseen"))[0] == pairs


@pytest.mark.parametrize(
    "current",
    [
        NEW.replace("step", "stride"),
        NEW.replace("data,", "data: list[int],"),
        NEW.replace("data,", "data: Sequence[int],"),
        NEW.replace("def merge", "def _merge"),
        NEW.replace("return", "yield"),
        "@wrap\n" + NEW,
        "bad (",
    ],
)
def test_rejects_incompatible_or_unparseable_head(tmp_path: Path, current: str) -> None:
    assert not client(tmp_path, current=current)[0]


@pytest.mark.parametrize(
    "case",
    [
        CASE.replace("from lib", "from unrelated"),
        CASE.replace("[1, 2, 3]", "read()"),
        CASE.replace("[1, 2, 3]", "[1]*9999999"),
        CASE.replace("step=2", "extra=2"),
        CASE.replace("private", "p" * 30),
        CASE.replace("assert subject", "assert other"),
    ],
)
def test_no_unrelated_calls_or_opaque_data(tmp_path: Path, case: str) -> None:
    assert not client(tmp_path, case=case)[0]


def test_old_iterator_examples_keep_priority_and_each_subject_gets_one_pair(tmp_path: Path) -> None:
    prior = OLD.replace(
        "    return", '    """\n    >>> merge(\'p\', [7], step=1)\n    """\n    return'
    )
    current = prior.replace("sum(data)", "len(data)")
    (tmp_path / "lib.py").write_text(prior)
    (tmp_path / "test_prior.py").write_text(
        CASE + CASE.replace("test_read", "test_extra").replace("private", "public")
    )
    changes = windows("lib.py", prior, current, {5})
    original = pairs_for_change("lib.py", prior, current, {5})
    assert len(original) == 1
    assert not from_clients(tmp_path, changes, original)[0]
    assert len(from_clients(tmp_path, changes, [])[0]) == 1


def test_only_changes_in_existing_bodies_have_windows():
    assert not windows("lib.py", OLD, NEW, {1})
    assert not windows("lib.py", "", NEW, {2})
    assert not windows("tests/lib.py", OLD, NEW, {2})
    assert not windows("../lib.py", OLD, NEW, {2})
