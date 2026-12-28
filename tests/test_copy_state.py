"""Closed old-client shapes for the private deep copy experiment."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "corpus"))
from copy_state import candidates, sites  # noqa: E402

BASE = """from .options import Flags
class Document:
    def __init__(self, name):
        self.flags: Flags = Flags(name)
"""
HEAD = (
    BASE
    + """
    def __getstate__(self):
        return str(self.flags)

    def __setstate__(self, saved):
        self.flags = Flags(saved)
"""
)
FLAGS = """class Flags:
    @property
    def strict(self):
        return self._strict

    @strict.setter
    def strict(self, value: bool | None):
        self._strict = value
"""
CLIENT = """from sheet.document import Document as Doc
def test_doc():
    assert Doc("sheet>=1.2") == "ignored"

def test_option():
    flags.strict = True
"""


def assemble(root, module=FLAGS, example=CLIENT):
    (root / "src/sheet").mkdir(parents=True)
    (root / "src/sheet/options.py").write_text(module)
    (root / "test_sheet.py").write_text(example)
    (s,) = sites("src/sheet/document.py", BASE, HEAD, {6, 7, 9, 10})
    return candidates(root, [s])


def test_uses_two_previous_clients_and_no_expectations(tmp_path):
    pairs, limited, errors = assemble(tmp_path)
    assert not limited and not errors
    (pair,) = pairs
    original = pair.probe(0)
    copied = pair.probe(1)
    assert (
        original.setup
        == copied.setup
        == "_item = _subject('sheet>=1.2')\n_item.flags.strict = True"
    )
    assert original.expression == "_item.flags.strict"
    assert copied.expression == "_duplicate(_item).flags.strict"
    assert pair.calls == ("", "") and "ignored" not in str(pair)


@pytest.mark.parametrize(
    "text,replacement",
    [
        ("sheet>=1.2", "https://example.com"),
        ("True", "flag()"),
        ("True", "'yes'"),
        ('Doc("sheet>=1.2")', "Doc(name='sample')"),
        ("from sheet.document", "from other.document"),
        ("flags.strict", "flags.different"),
    ],
)
def test_no_unknown_constructor_or_boolean(tmp_path, text, replacement):
    assert not assemble(tmp_path, example=CLIENT.replace(text, replacement))[0]


def test_old_setter_and_hook_change_required(tmp_path):
    assert not assemble(tmp_path, module=FLAGS.replace("bool | None", "str"))[0]
    assert not sites("src/sheet/document.py", BASE, HEAD, {3})
    assert not sites("src/sheet/document.py", HEAD, HEAD, {7})
    assert not sites("src/sheet/document.py", BASE, "broken(", {1})
    assert not sites("tests/document.py", BASE, HEAD, {7})


def test_never_follow_unchecked_module(tmp_path):
    assemble(tmp_path)
    path = tmp_path / "src/sheet/options.py"
    path.rename(tmp_path / "copy.py")
    path.symlink_to(tmp_path / "copy.py")
    _, _, errors = candidates(tmp_path, sites("src/sheet/document.py", BASE, HEAD, {7}))
    assert errors == 1
