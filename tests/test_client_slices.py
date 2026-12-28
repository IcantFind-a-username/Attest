"""Closed input expressions for a development-only shadow measurement."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from attest.review.usage_traces import Target

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "corpus"))

import client_slices as slices  # noqa: E402


def expressions(root, tests, source="def generate(values, flag=False): return iter(values)"):
    (root / "lib.py").write_text(source)
    (root / "test_lib.py").write_text(tests)
    calls = slices.discover(root, [Target("lib.py", 1, ("generate", "Box", "take"))])
    return [(x.source, x.spec.expression) for x in calls.calls]


def test_wrapper_and_old_keyword_names_but_no_assertion(tmp_path):
    result = expressions(
        tmp_path,
        """from lib import generate as g
def test_consumed():
    assert 'answer' == str(tuple(g([1, 2], True)))
""",
    )
    assert ("test_observer", "tuple(_subject([1, 2], True))") in result
    assert ("test_keyword", "tuple(_subject(values=[1, 2], flag=True))") in result
    assert all("answer" not in e for _, e in result)


def test_example_extracts_only_the_input(tmp_path):
    result = expressions(
        tmp_path,
        "",
        '''def generate(values, /, flag=False):
    """
    >>> list(generate(range(3), True))
    ['not an input']
    >>> generate(load())
    """
    return values
''',
    )
    assert ("doc_observer", "list(_subject(range(3), True))") in result
    assert ("doc_keyword", "list(_subject(range(3), flag=True))") in result
    assert all("load" not in e and "not an input" not in e for _, e in result)


@pytest.mark.parametrize(
    "line",
    [
        "g([load()])",
        "g(range(999999))",
        "g(*[[1, 2]])",
        "g([1], **opts)",
        "g(unknown)",
        "g = other\n    g([1])",
        "g()",
        "g([1], flag=True, extra=True)",
    ],
)
def test_unclosed_or_unbound_inputs_are_not_copied(tmp_path, line):
    assert not expressions(tmp_path, "from lib import generate as g\ndef test_a():\n    " + line)


def test_fresh_receiver_and_no_executable_setup(tmp_path):
    values = expressions(
        tmp_path,
        """import lib
def test_one():
    assert list(lib.Box('k').take(3)) == [99]
""",
        """class Box:
    def __init__(self, k): self.key=k
    def take(self, n): return range(n)
""",
    )
    assert ("test_observer", "list(_subject('k').take(3))") in values


def test_old_binding_is_not_taken_from_another_namespace(tmp_path):
    assert not expressions(tmp_path, "from other import generate\ndef test_a(): generate([3])")


def test_new_inputs_exclude_old_calls_and_duplicate_hits(tmp_path, monkeypatch):
    import json
    from dataclasses import asdict

    import slice_audit as audit

    pair = audit.client.Pair("toy", "1" * 40, "2" * 40)
    monkeypatch.setattr(audit.j, "cohort", lambda: {pair: "secondary"})
    target = tmp_path / "plan.jsonl"
    monkeypatch.setattr(audit, "PLAN", target)

    def job(name, index):
        return dict(
            pair=asdict(pair),
            unit=pair.head + "-s" + str(index),
            calls=[dict(spec={"expression": name})],
            change=dict(path="a.py"),
        )

    monkeypatch.setattr(audit.j, "read", lambda d: [dict(jobs=[job("old", 0)])])
    for names in [["new"], ["old"], ["new", "new"]]:
        record = dict(
            pair=asdict(pair), had_calls=True, jobs=[job(n, i) for i, n in enumerate(names)]
        )
        target.write_text(json.dumps(record) + "\n")
        monkeypatch.setattr(audit, "REGISTERED", audit._digest(target.read_text()))
        if names == ["new"]:
            assert audit.read() == [record]
        else:
            with pytest.raises(ValueError, match="repeated"):
                audit.read()
    target.write_text("")
    with pytest.raises(ValueError, match="unknown plan"):
        audit.read()


def test_abstentions_cannot_be_dropped_or_manufacture_precision(tmp_path, monkeypatch, capsys):
    import json

    import slice_audit as audit

    pairs = [audit.client.Pair("lib", "a" * 40, str(i) * 40) for i in [1, 2]]
    monkeypatch.setattr(audit.j, "cohort", lambda: dict.fromkeys(pairs, "survival"))
    monkeypatch.setattr(audit, "TRIALS", tmp_path)
    job = {"unit": "no-env", "calls": [{"sources": ["test_closed"]}]}
    rows = [
        {"runtime": {"status": "empty"}, "had_calls": False, "jobs": []},
        {"runtime": {"status": "base_unavailable"}, "had_calls": False, "jobs": [job]},
    ]
    monkeypatch.setattr(audit, "read", lambda: rows)
    with pytest.raises(ValueError, match="inventory"):
        audit.audit()
    root = tmp_path / "no-env"
    root.mkdir()
    result = dict(
        unit="no-env",
        index=0,
        plan=audit.REGISTERED,
        certification="backend_unavailable",
        receipt="",
        bundle="",
    )
    path = root / "trials.jsonl"
    audit._append(path, result)
    audit.audit()
    report = json.loads(capsys.readouterr().out)
    assert report["totals"]["survival"]["edges"] == 2
    assert report["totals"]["survival"]["reasons"] == {"backend_unavailable": 1}
    assert report["precision"] is None and report["major_recall"] is None
    audit._append(path, result)
    with pytest.raises(ValueError, match="duplicated"):
        audit.audit()
