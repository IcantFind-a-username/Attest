"""Real commits, separate guarded pytest calls, no model or network."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from attest.execution.local_adapter import LocalDevelopmentAdapter
from attest.review.config import ReviewConfig
from attest.review.ledger import Ledger
from attest.review.proposer import MockProvider
from attest.review.run import run_review

BEFORE = """def zone(minutes: int | float):
    return "%02d%02d".format(*divmod(minutes, 60))
"""
AFTER = BEFORE.replace("%02d%02d", "{:02d}{:02d}")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.email=probe@example.test",
            "-c",
            "user.name=probe",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def revisions(repo: Path, before: str = BEFORE, after: str = AFTER) -> tuple[str, str]:
    git(repo, "init", "-b", "main")
    for name, source in (("base", before), ("head", after)):
        (repo / "clockwork.py").write_text(source)
        git(repo, "add", "clockwork.py")
        git(repo, "commit", "-m", name)
    return git(repo, "rev-parse", "HEAD^"), git(repo, "rev-parse", "HEAD")


def test_silent_proposer_still_measures_the_pair_without_publishing(tmp_path: Path) -> None:
    base, head = revisions(tmp_path)
    provider = MockProvider(['{"findings": []}'])
    review = run_review(
        tmp_path,
        base,
        ReviewConfig(k_samples=1, tier0_commands=[]),
        provider,
        task_id="example",
        verify=True,
        adapter=LocalDevelopmentAdapter(),
        relation_shadow=True,
    )
    assert not review.deferred_reason
    assert not review.results and not review.published and not review.certified
    assert provider.calls == 1
    rows = Ledger(tmp_path).entries()
    assert not any(row["kind"] in {"verification", "certification"} for row in rows)
    (record,) = [r for r in rows if r["kind"] == "relation_shadow"]
    assert (record["base_sha"], record["head_sha"]) == (base, head)
    assert record["task_id"] == "example"
    assert record["lost_agreement"] == 1
    (pair,) = record["observations"]
    assert pair["symbol"] == "zone" and pair["path"] == "clockwork.py"
    assert pair["outcome"] == "lost_agreement"
    assert pair["calls"] == ["zone(1)", "zone(1.0)"]
    assert pair["base"] == ["value", "value"]
    assert pair["head"] == ["value", "ValueError"]
    assert pair["runs"] == 12
    assert "%02d" not in json.dumps(record)
    assert git(tmp_path, "worktree", "list", "--porcelain").count("worktree ") == 1


def shadow(repo: Path, base: str, head: str, timeout: float = 90.0):
    import time

    from attest.review.executor import ExecutorLimits
    from attest.review.relation_shadow import run_relation_shadow

    run_relation_shadow(
        repo,
        task_id="probe",
        base_sha=base,
        head_sha=head,
        limits=ExecutorLimits(),
        deadline=time.monotonic() + timeout,
        ledger=Ledger(repo),
        adapter=LocalDevelopmentAdapter(),
    )
    (row,) = Ledger(repo).entries()
    return row


def test_one_branch_changed_while_its_counterpart_did_not(tmp_path: Path) -> None:
    before = (
        "def compute(x: int | float):\n    if isinstance(x, float):\n"
        "        return int(x)\n    return x\n"
    )
    base, head = revisions(tmp_path, before, before.replace("return int(x)", "return 2"))
    row = shadow(tmp_path, base, head)
    (pair,) = row["observations"]
    assert pair["outcome"] == "lost_agreement"
    assert pair["head"] == ["value", "value"]
    assert pair["executed_change"] == [False, True]


def test_common_output_shift_is_not_a_lost_relation(tmp_path: Path) -> None:
    source = "def compute(x: int | float):\n    return int(x)\n"
    base, head = revisions(tmp_path, source, source.replace("int(x)", "99"))
    row = shadow(tmp_path, base, head)
    assert row["observations"][0]["outcome"] == "agreement"
    assert row["lost_agreement"] == row["deferred"] == 0


def test_equal_exceptions_on_base_are_not_success(tmp_path: Path) -> None:
    base, head = revisions(tmp_path, AFTER.replace("return", "raise TypeError  #"), AFTER)
    record = shadow(tmp_path, base, head)
    assert record["deferred"] == 1 and record["lost_agreement"] == 0
    (pair,) = record["observations"]
    assert pair["reason"] == "no_base_agreement" and pair["runs"] == 6


def test_deadline_and_missing_coverage_never_imply_agreement(tmp_path: Path) -> None:
    base, head = revisions(tmp_path)
    result = shadow(tmp_path, base, head, 0)
    assert result["reason"] == "deadline" and not result["observations"]
    assert result["eligible_pairs"] is None


def test_head_can_change_only_an_unobserved_branch(tmp_path: Path) -> None:
    source = "def f(x: int | float):\n    if x > 100:\n        return 4\n    return int(x)\n"
    base, head = revisions(tmp_path, source, source.replace("return 4", "return 5"))
    row = shadow(tmp_path, base, head)
    assert row["deferred"] == 1
    assert row["observations"][0]["reason"] == "missed_change"


def test_budget_is_shared_across_the_whole_diff(tmp_path: Path) -> None:
    functions = [BEFORE.replace("zone", f"f{i}") for i in range(4)]
    source = "\n".join(functions).replace("return ", "raise ValueError  #")
    base, head = revisions(tmp_path, source, source.replace("ValueError", "TypeError"))
    row = shadow(tmp_path, base, head)
    assert row["eligible_pairs"] == 4
    assert [p["symbol"] for p in row["observations"]] == ["f0", "f1"]
    assert row["unattempted"] == 2 and row["deferred"] == 2


def test_relation_only_cli_needs_neither_a_model_nor_a_generated_candidate(
    tmp_path: Path,
    capsys,
    monkeypatch,
) -> None:
    from attest.cli.main import main
    from attest.execution.backends import BackendSelection
    from attest.review import relation_shadow

    base, head = revisions(tmp_path)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    adapter = LocalDevelopmentAdapter()

    def trusted_fixture(tree, *, production, remaining_s):
        return BackendSelection(adapter, adapter.profile, "trusted test fixture")

    monkeypatch.setattr(relation_shadow, "select_backend", trusted_fixture)
    args = ["--repo", str(tmp_path), "review", "--base", base, "--relations", "only", "--json"]
    assert main(args) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["kind"] == "relation_shadow" and output["head_sha"] == head
    assert output["lost_agreement"] == 1
    assert [r["kind"] for r in Ledger(tmp_path).entries()] == ["relation_shadow"]


def test_repository_policy_can_disable_observation_even_if_head_reenables_it(
    tmp_path: Path,
) -> None:
    (tmp_path / ".attest.toml").write_text("enabled = false\n")
    git(tmp_path, "init", "-b", "main")
    git(tmp_path, "add", ".attest.toml")
    base, _ = revisions(tmp_path)
    (tmp_path / ".attest.toml").write_text("enabled = true\n")
    git(tmp_path, "commit", "-am", "change config")
    result = shadow(tmp_path, base, git(tmp_path, "rev-parse", "HEAD"))
    assert result["reason"] == "disabled"
    assert not result["observations"]


def test_only_mode_errors_before_running_when_no_base_is_given(tmp_path: Path, capsys) -> None:
    from attest.cli.main import main

    revisions(tmp_path)
    assert main(["--repo", str(tmp_path), "review", "--relations", "only"]) == 2
    assert "--base" in capsys.readouterr().err
    assert not Ledger(tmp_path).entries()


def test_rename_does_not_hide_an_independent_change(tmp_path: Path) -> None:
    git(tmp_path, "init", "-b", "main")
    (tmp_path / "a.py").write_text("x = 1\n" * 8)
    git(tmp_path, "add", "a.py")
    base, _ = revisions(tmp_path)
    git(tmp_path, "mv", "a.py", "b.py")
    (tmp_path / "b.py").write_text("x = 1\n" * 8 + "y = 2\n")
    git(tmp_path, "commit", "-am", "rename module")
    record = shadow(tmp_path, base, git(tmp_path, "rev-parse", "HEAD"))
    assert record["lost_agreement"] == 1


def test_deferred_or_missing_backend_cannot_fall_back_to_host(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    from attest.cli.main import main
    from attest.execution.backends import BackendSelection
    from attest.review import relation_shadow

    base, _ = revisions(tmp_path)
    monkeypatch.setenv("ATTEST_EXECUTOR", "local")

    def unavailable(tree, *, production, remaining_s):
        return BackendSelection(None, "linux-container-v1", "missing")

    monkeypatch.setattr(relation_shadow, "select_backend", unavailable)
    assert main(["--repo", str(tmp_path), "review", "--base", base, "--relations", "only"]) == 0
    output = capsys.readouterr().out
    assert "backend_unavailable" in output
    (row,) = Ledger(tmp_path).entries()
    assert row["unattempted"] == 1 and not row["observations"]


def test_empty_observation_cannot_be_treated_as_a_measured_return(tmp_path: Path) -> None:
    before = "def f(x: int | float):\n    return int(x)\n"
    base, head = revisions(tmp_path, before, BEFORE)
    row = shadow(tmp_path, base, head)
    assert row["eligible_pairs"] == 0 and row["reason"] == "no_supported_pair"


def test_diverged_refs_use_merge_base_and_ignore_dirty_files(tmp_path: Path) -> None:
    base, head = revisions(tmp_path)
    git(tmp_path, "switch", "-c", "other", base)
    (tmp_path / "clockwork.py").write_text("def zone(x): pass\n")
    git(tmp_path, "commit", "-am", "unrelated change")
    other = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "switch", "main")
    (tmp_path / "clockwork.py").write_text("uncommitted\n")
    row = shadow(tmp_path, other, head)
    assert row["base_sha"] == base and row["lost_agreement"] == 1
    assert (tmp_path / "clockwork.py").read_text() == "uncommitted\n"


def test_ordinary_review_cannot_be_opted_in_by_repository_config(tmp_path: Path) -> None:
    from attest.review.config import load_config

    base, _ = revisions(tmp_path)
    (tmp_path / ".attest.toml").write_text('relation_shadow = true\nrelations = "only"\n')
    run_review(
        tmp_path,
        base,
        load_config(tmp_path),
        MockProvider(['{"findings": []}']),
        verify=True,
        adapter=LocalDevelopmentAdapter(),
    )
    assert not any(r["kind"] == "relation_shadow" for r in Ledger(tmp_path).entries())


def test_shadow_cannot_follow_a_moving_head_during_discovery(tmp_path: Path) -> None:
    base, head = revisions(tmp_path)

    class MovingHead(MockProvider):
        def sample(self, *args, **kwargs):
            git(tmp_path, "commit", "--allow-empty", "-m", "later commit")
            return super().sample(*args, **kwargs)

    run_review(
        tmp_path,
        base,
        ReviewConfig(k_samples=1, tier0_commands=[]),
        MovingHead(['{"findings": []}']),
        verify=True,
        relation_shadow=True,
        adapter=LocalDevelopmentAdapter(),
        verification_timeout_s=0,
    )
    (row,) = [r for r in Ledger(tmp_path).entries() if r["kind"] == "relation_shadow"]
    assert git(tmp_path, "rev-parse", "HEAD") != head
    assert row["head_sha"] == head


def test_cli_explains_a_lost_normalization_without_disclosing_values(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    from attest.cli.main import main
    from attest.execution.backends import BackendSelection
    from attest.review import relation_shadow

    before = "def key(text):\n    return 'not-for-output' + text.strip()\n"
    base, _ = revisions(tmp_path, before, before.replace("text.strip()", "text"))
    adapter = LocalDevelopmentAdapter()

    def trusted_fixture(tree, *, production, remaining_s):
        return BackendSelection(adapter, adapter.profile, "trusted test fixture")

    monkeypatch.setattr(relation_shadow, "select_backend", trusted_fixture)
    assert main(["--repo", str(tmp_path), "review", "--base", base, "--relations", "only"]) == 0
    output = capsys.readouterr().out
    assert "key('a')" in output and "key(' a ')" in output
    assert "lost_agreement" in output and "different repr" in output
    (row,) = Ledger(tmp_path).entries()
    assert "not-for-output" not in output + json.dumps(row)
    assert row["observations"][0]["basis"] == "base_operation"


def test_subject_named_repr_cannot_override_the_measurement(tmp_path: Path) -> None:
    before = "def repr(x: float):\n    return int(x)\n"
    base, head = revisions(tmp_path, before, before.replace("int(x)", "int(x) + 1"))
    row = shadow(tmp_path, base, head)
    (pair,) = row["observations"]
    assert pair["calls"] == ["repr(1)", "repr(1.0)"]
    assert pair["outcome"] == "agreement" and pair["runs"] == 12


def test_marker_requires_a_complete_run_and_a_usable_junit_value() -> None:
    import base64
    from dataclasses import replace

    import pytest

    from attest.review.executor import ExecutionOutcome, ExecutionResult
    from attest.review.probe import MARKER, PROBE_TEST_NAME
    from attest.review.relation_shadow import Unobserved, _read

    def marker(kind: str, detail: str) -> str:
        encoded = base64.b64encode(json.dumps(dict(kind=kind, detail=detail)).encode())
        return f"AssertionError: {MARKER} {encoded.decode()}"

    message = marker("value", "1")
    receipt = ExecutionResult(
        ExecutionOutcome.REPRODUCED,
        "",
        1,
        message,
        "",
        1.0,
        True,
        collected_count=1,
        test_node=f"test_repro.py::{PROBE_TEST_NAME}",
        test_file_digest="a" * 64,
        executed_lines=(7,),
        failure_message=message,
    )
    for bad in (
        replace(receipt, failure_message=""),
        replace(receipt, failure_message=message + " trailing output"),
        replace(receipt, executed_lines=(2,)),
        replace(receipt, test_file_digest="b" * 64),
        replace(receipt, fresh_state=False),
        replace(receipt, network_blocked=False),
        replace(receipt, failure_message=marker("warning", "UserWarning")),
        replace(receipt, failure_message=marker("value", "")),
    ):
        with pytest.raises(Unobserved):
            _read(bad, range(6, 9), "a" * 64)


def test_documented_multi_argument_iterator_regression_stays_private(tmp_path: Path) -> None:
    old = '''def score(offset, rows):
    """>>> score(2, ['kiwi', 'apple'])"""
    return offset + sum(map(len, rows))
'''
    new = old.replace("return offset", "if len(rows) == 0: return offset\n    return offset")
    base, head = revisions(tmp_path, old, new)
    row = shadow(tmp_path, base, head)
    (pair,) = row["observations"]
    assert pair["outcome"] == "lost_agreement"
    assert pair["base"] == ["value", "value"]
    assert pair["head"] == ["value", "TypeError"]
    assert pair["basis"] == "base_example" and pair["runs"] == 12
    assert len(pair["test_digests"]) == 2 and "kiwi" not in json.dumps(row)
    assert pair["calls"] == [] and not (tmp_path / ".attest/evidence").exists()


def test_variadic_pair_detects_consuming_an_input_twice(tmp_path: Path) -> None:
    old = """def draw(*pools, copies=1):
    rows = list(map(tuple, pools)) * copies
    return tuple(row[0] for row in rows)
"""
    new = old.replace("list(map(tuple, pools)) * copies", "list(map(tuple, pools * copies))")
    base, head = revisions(tmp_path, old, new)
    row = shadow(tmp_path, base, head)
    (pair,) = row["observations"]
    assert pair["outcome"] == "lost_agreement"
    assert pair["head"] == ["value", "IndexError"]
    assert pair["basis"] == "base_repetition" and pair["runs"] == 12


def test_cli_identifies_redacted_examples_without_exposing_arguments(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    from attest.cli.main import main
    from attest.execution.backends import BackendSelection
    from attest.review import relation_shadow

    old = '''def count(rows):
    """>>> count(['private123'])"""
    return len(list(rows))
'''
    base, _ = revisions(tmp_path, old, old.replace("len(list(rows))", "len(rows)"))
    adapter = LocalDevelopmentAdapter()
    monkeypatch.setattr(
        relation_shadow,
        "select_backend",
        lambda *a, **kw: BackendSelection(adapter, adapter.profile, "trusted local fixture"),
    )
    assert main(["--repo", str(tmp_path), "review", "--base", base, "--relations", "only"]) == 0
    text = capsys.readouterr().out
    assert "count: sequence vs single-pass iterator" in text
    assert "lost_agreement" in text and "TypeError" in text
    assert "private123" not in text


def test_committed_base_client_exercises_two_argument_api_without_leaking_literals(
    tmp_path: Path,
) -> None:
    git(tmp_path, "init", "-b", "main")
    old = "def label(values, prefix):\n    return prefix + str(sum(values))\n"
    new = old.replace("sum(values)", "sum(values) if len(values) else 0")
    case = """from clockwork import label as make
def test_display():
    assert make([2, 4], prefix='privateMark') == 'expected'
"""
    for rev, source, tests in (("base", old, case), ("head", new, "")):
        (tmp_path / "clockwork.py").write_text(source)
        (tmp_path / "test_old.py").write_text(tests)
        git(tmp_path, "add", ".")
        git(tmp_path, "commit", "-m", rev)
    (tmp_path / "test_old.py").write_text(case.replace("privateMark", "dirty"))
    row = shadow(tmp_path, git(tmp_path, "rev-parse", "HEAD^"), git(tmp_path, "rev-parse", "HEAD"))
    assert row["eligible_pairs"] == 1
    (pair,) = row["observations"]
    assert pair["basis"] == "base_client" and pair["calls"] == []
    assert pair["runs"] == 12 and pair["outcome"] == "lost_agreement"
    assert pair["head"] == ["value", "TypeError"]
    assert not any(x in json.dumps(row) for x in ["privateMark", "expected", "dirty"])
    assert git(tmp_path, "worktree", "list", "--porcelain").count("worktree ") == 1


def test_position_pair_materializes_old_test_without_copying_secret(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from attest.cli.main import main
    from attest.execution.backends import BackendSelection
    from attest.review import relation_shadow

    adapter = LocalDevelopmentAdapter()

    def trusted_fixture(tree, *, production, remaining_s):
        assert production
        return BackendSelection(adapter, adapter.profile, "trusted test fixture")

    monkeypatch.setattr(relation_shadow, "select_backend", trusted_fixture)
    git(tmp_path, "init", "-b", "main")
    old = "def render(value, suffix=''):\n    yield value + suffix\n"
    new = (
        "def render(value, mode='raw', suffix=''):\n"
        "    yield value + suffix if mode=='raw' else value\n"
    )
    case = """from clockwork import render as show
def test_old():
    assert list(show("ClientText", "PrivateSuffix")) == ["old answer"]
"""
    for rev, source, tests in (("base", old, case), ("head", new, "")):
        (tmp_path / "clockwork.py").write_text(source)
        (tmp_path / "test_old.py").write_text(tests)
        git(tmp_path, "add", ".")
        git(tmp_path, "commit", "-m", rev)
    (tmp_path / "test_old.py").write_text(case.replace("PrivateSuffix", "DirtyInput"))
    assert main(["--repo", str(tmp_path), "review", "--base", "HEAD^", "--relations", "only"]) == 0
    output = capsys.readouterr().out
    assert "render: positional vs keyword arguments" in output
    assert "lost_agreement" in output and "(12 runs)" in output
    (row,) = Ledger(tmp_path).entries()
    assert row["eligible_pairs"] == 1
    (pair,) = row["observations"]
    assert pair["basis"] == "base_position" and pair["calls"] == []
    assert pair["runs"] == 12 and pair["outcome"] == "lost_agreement"
    assert pair["head"] == ["value", "value"] and pair["executed_change"] == [True, True]
    recorded = json.dumps(list(Ledger(tmp_path).entries()))
    assert all(
        s not in recorded and s not in output
        for s in ("ClientText", "PrivateSuffix", "DirtyInput", "old answer")
    )


def test_callback_consumed_twice_is_visible_only_in_private_pair(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from attest.cli.main import main
    from attest.execution.backends import BackendSelection
    from attest.review import relation_shadow

    adapter = LocalDevelopmentAdapter()

    def backend(tree, *, production, remaining_s):
        assert production
        return BackendSelection(adapter, adapter.profile, "synthetic callback")

    monkeypatch.setattr(relation_shadow, "select_backend", backend)
    git(tmp_path, "init", "-b", "main")
    before = """def _build(cls, convert):
    fields = list(cls.__annotations__)
    for field in fields:
        assert field
    if convert:
        fields = convert(cls, fields)
    fields = [field for field in fields]
    def create(**kwargs):
        return type('Result', (), {k: kwargs[k] for k in fields})()
    return create

def records(*, convert):
    return lambda c: _build(c, convert)
"""
    loop = "    for field in fields:\n        assert field\n"
    after = before.replace(loop, "").replace("    fields = [field", loop + "    fields = [field")
    client = """import clockwork as api
def test_example():
    @api.records(convert=lambda cls, personal: list(personal))
    class PrivateClient:
        client_field: int
    assert False, "external example"
"""
    for rev, source, tests in (("base", before, client), ("head", after, "")):
        (tmp_path / "clockwork.py").write_text(source)
        (tmp_path / "test_old.py").write_text(tests)
        git(tmp_path, "add", ".")
        git(tmp_path, "commit", "-m", rev)
    (tmp_path / "test_old.py").write_text(client.replace("client_field", "dirty"))
    assert main(["--repo", str(tmp_path), "review", "--base", "HEAD^", "--relations", "only"]) == 0
    text = capsys.readouterr().out
    (entry,) = Ledger(tmp_path).entries()
    assert entry["kind"] == "relation_shadow"
    assert entry["lost_agreement"] == 1
    (pair,) = entry["observations"]
    assert pair["basis"] == "base_callback" and not pair["calls"]
    assert pair["runs"] == 12 and pair["head"] == ["value", "AttributeError"]
    assert pair["executed_change"] == [True, True]
    assert "callback" in text and "lost_agreement" in text
    for literal in ("personal", "client_field", "PrivateClient", "external example", "dirty"):
        assert literal not in text and literal not in json.dumps(entry)


def test_copy_uses_a_committed_setting_and_keeps_its_input_private(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from attest.cli.main import main
    from attest.execution.backends import BackendSelection
    from attest.review import relation_shadow

    adapter = LocalDevelopmentAdapter()

    def backend(tree, *, production, remaining_s):
        assert production
        return BackendSelection(adapter, adapter.profile, "synthetic copy")

    monkeypatch.setattr(relation_shadow, "select_backend", backend)
    git(tmp_path, "init", "-b", "main")
    package = tmp_path / "layout"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "options.py").write_text("""class Flags:
    def __init__(self, key):
        self.key = key
        self._enabled = None

    @property
    def enabled(self):
        return self._enabled

    @enabled.setter
    def enabled(self, value: bool):
        self._enabled = value
""")
    before = """from .options import Flags
class Sheet:
    def __init__(self, key):
        self.options = Flags(key)
"""
    after = (
        before
        + """
    def __getstate__(self):
        return self.options.key

    def __setstate__(self, key):
        self.options = Flags(key)
"""
    )
    example = """from layout.document import Sheet
from layout.options import Flags as F
def test_construct():
    assert Sheet("PrivateClientInput")
def test_flag():
    option = F("DoNotCopy")
    option.enabled = False
    assert False, "test answer"
"""
    for rev, source, examples in [("base", before, example), ("head", after, "")]:
        (package / "document.py").write_text(source)
        (tmp_path / "test_doc.py").write_text(examples)
        git(tmp_path, "add", ".")
        git(tmp_path, "commit", "-m", rev)
    (tmp_path / "test_doc.py").write_text(example.replace("PrivateClientInput", "Uncommitted"))
    assert main(["--repo", str(tmp_path), "review", "--base", "HEAD^", "--relations", "only"]) == 0
    (entry,) = Ledger(tmp_path).entries()
    assert entry["lost_agreement"] == 1
    (result,) = entry["observations"]
    assert result["executed_change"] == [False, True]
    assert result["calls"] == [] and result["basis"] == "base_copy"
    assert result["runs"] == 12 and result["outcome"] == "lost_agreement"
    text = capsys.readouterr().out
    assert "deep copy" in text
    for value in ("PrivateClientInput", "DoNotCopy", "test answer", "Uncommitted"):
        assert value not in text and value not in json.dumps(entry)


def test_generator_checks_a_real_call_without_exposing_arguments(tmp_path: Path) -> None:
    git(tmp_path, "init", "-b", "main")
    original = (
        "from typing import Iterable\n"
        "def records(data: Iterable[str]):\n"
        "    yield 'x' * 2000\n"
        "    yield from data\n"
    )
    changed = original.replace("yield from data", "list(data)\n    yield from data")
    example = (
        "from clockwork import records\n"
        "def test_data():\n"
        "    assert list(records(['privateMark'])) == ['privateMark']\n"
    )
    for label, code, test in [("old", original, example), ("new", changed, "")]:
        (tmp_path / "clockwork.py").write_text(code)
        (tmp_path / "test_use.py").write_text(test)
        git(tmp_path, "add", ".")
        git(tmp_path, "commit", "-m", label)
    row = shadow(tmp_path, git(tmp_path, "rev-parse", "HEAD^"), git(tmp_path, "rev-parse", "HEAD"))
    assert row["lost_agreement"] == 1
    (trial,) = row["observations"]
    assert trial["runs"] == 12 and trial["basis"] == "base_generator"
    assert not trial["calls"] and "privateMark" not in json.dumps(row)
    assert trial["head"] == ["value", "value"] and trial["executed_change"] == [True, True]
