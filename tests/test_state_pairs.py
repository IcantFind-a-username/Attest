"""Old public clients only, no historical expected answers or private state."""

from __future__ import annotations

from pathlib import Path

import pytest

from attest.review.state_pairs import StatePair, state_pairs, state_sites

BASE = """from .profiles import Options as Settings
class Canvas:
    def __init__(self, title):
        self.profile = Settings(title)
"""
HEAD = (
    BASE
    + """
    def __getstate__(self):
        return str(self.profile)
    def __setstate__(self, value):
        self.profile = Settings(value)
"""
)
CLIENT = """from shapes.canvas import Canvas as Target
from shapes.profiles import Options
def test_old():
    assert Target('sample>=1.0') == 'ExpectedAnswer'
def test_options():
    opt = Options('unused')
    opt.enabled = False
"""
PROFILE = """class Options:
    @property
    def enabled(self):
        return self._enabled
    @enabled.setter
    def enabled(self, value: bool | None):
        self._enabled = value
"""
PATH = "src/shapes/canvas.py"
SITES = state_sites(PATH, BASE, HEAD, {6, 7, 8, 9})


def plan(root: Path, client=CLIENT, profile=PROFILE):
    package = root / "src/shapes"
    package.mkdir(parents=True, exist_ok=True)
    (package / "profiles.py").write_text(profile)
    (root / "test_client.py").write_text(client)
    return state_pairs(root, SITES)


def test_direct_owner_and_constructor_are_resolved_and_rebuilt(tmp_path):
    (pair,), limited, missed = plan(tmp_path)
    assert not limited and missed == 0
    assert isinstance(pair, StatePair) and pair.flag is False
    assert pair.changed == (7, 9) and pair.path == PATH
    assert pair.calls == ("", "")
    left, right = pair.probe(0), pair.probe(1)
    assert (
        left.setup
        == right.setup
        == "_item = _subject('sample>=1.0')\n_item.profile.enabled = False"
    )
    assert left.expression == "_item.profile.enabled"
    assert right.expression == "_duplicate(_item).profile.enabled"
    assert "ExpectedAnswer" not in str(pair) and "unused" not in str(pair)


@pytest.mark.parametrize(
    "before,after",
    [
        ("shapes.profiles", "other.profiles"),
        ("shapes.canvas", "other.canvas"),
        ("opt = Options", "opt = Other"),
        ("opt.enabled", "other.enabled"),
        ("opt.enabled", "opt.extra"),
        ("opt.enabled = False", "opt.enabled = 0"),
        ("opt.enabled = False", "opt.enabled = choose()"),
        ("opt.enabled", "opt = other\n    opt.enabled"),
        ("opt.enabled", "if enabled:\n        opt = other\n    opt.enabled"),
        ("opt.enabled", "assert (opt := other)\n    opt.enabled"),
        ("test_options()", "test_options(Options)"),
        ("test_old()", "test_old(Target)"),
        ("test_old()", "training()"),
        ("Target('sample>=1.0')", "Target(fixture)"),
        ("sample>=1.0", "file/path"),
        ("sample>=1.0", "x" * 73),
        ("def test_old", "Target = Alternate\ndef test_old"),
        ("def test_old", "from bad import Target\ndef test_old"),
        ("opt = Options", "opt: object = Options"),
    ],
)
def test_unbound_or_computed_examples_produce_no_input(tmp_path, before, after):
    assert plan(tmp_path, CLIENT.replace(before, after))[0] == []


@pytest.mark.parametrize(
    "change",
    [
        ("@enabled.setter", "@write"),
        ("value: bool | None", "value: str"),
        ("value: bool | None", "value"),
        ("class Options:", "class Other:"),
        ("self, value", "self, x, value"),
    ],
)
def test_require_a_boolean_setter_in_the_base_class(tmp_path, change):
    assert not plan(tmp_path, profile=PROFILE.replace(*change))[0]


@pytest.mark.parametrize(
    "base,head,touched",
    [
        (BASE, HEAD, {6, 8}),
        (BASE, HEAD, {1, 3}),
        (HEAD, HEAD, {7}),
        (BASE, "def broken(", {1}),
        (BASE, HEAD + HEAD, {7}),
        (BASE.replace("from .profiles", "from other"), HEAD, {7}),
        (BASE.replace("self.profile", "self._profile"), HEAD, {7}),
        (BASE.replace("Settings(title)", "factory(title)"), HEAD, {7}),
    ],
)
def test_requires_a_real_new_hook_body_and_public_previous_constructor(base, head, touched):
    assert not state_sites(PATH, base, head, touched)


def test_no_test_module_or_indirect_old_tree(tmp_path):
    assert not state_sites("test_case.py", BASE, HEAD, {7})
    plan(tmp_path)
    file = tmp_path / "src/shapes/profiles.py"
    file.rename(tmp_path / "copy.py")
    file.symlink_to(tmp_path / "copy.py")
    assert state_pairs(tmp_path, SITES) == ([], False, 1)


def test_budget_accounts_for_supporting_source_and_clients(tmp_path, monkeypatch):
    from attest.review import state_pairs as module

    monkeypatch.setattr(module, "_MAX_TOTAL", len(PROFILE) + len(CLIENT) - 1)
    assert plan(tmp_path) == ([], True, 0)


def test_reject_stable_unrelated_values_as_an_agreement(tmp_path, monkeypatch):
    from attest.review.executor import ExecutorLimits
    from attest.review.probe import Observation
    from attest.review.relation_shadow import _Experiment

    (pair,), _, _ = plan(tmp_path)
    values = iter(["False", "False", "True", "False"])

    def fake(self, candidate, pair, side, arm, sha, tree, spec, row):
        row["runs"] += 3
        return Observation("value", next(values)), frozenset({7})

    monkeypatch.setattr(_Experiment, "_repeat", fake)
    row = _Experiment(tmp_path, "test", None, ExecutorLimits(), 0, lambda: 0).measure(
        pair, (("base", tmp_path), ("head", tmp_path))
    )
    assert row["reason"] == "option_not_observed" and row["outcome"] == "deferred"
