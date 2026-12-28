"""Synthetic process checks, never treated as human review or product accuracy."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "corpus"))
import blind_ballots as ballots  # noqa:E402


def test_unresolved_agreement_is_not_a_clean_case():
    rows = [("major", "major", "")] * 19 + [("unresolved", "unresolved", "unresolved")]
    result = ballots.reduce("opportunity", rows)
    assert result["unresolved"] == 1 and result["initial_disputes"] == 1
    assert not result["complete"]


def test_reliability_uses_first_votes_and_threshold_is_exact():
    ok = ballots.reduce(
        "finding", [("correct", "correct", "")] * 19 + [("wrong", "correct", "wrong")]
    )
    assert ok["complete"] and ok["final"] == {"wrong": 1, "correct": 19}
    bad = ballots.reduce(
        "finding", [("correct", "correct", "")] * 18 + [("wrong", "correct", "wrong")]
    )
    assert not bad["complete"] and bad["unresolved"] == 0
    assert bad["precision"] is None and bad["major_recall"] is None
    with pytest.raises(ValueError, match="override"):
        ballots.reduce("finding", [("wrong", "wrong", "correct")])
    with pytest.raises(ValueError, match="no rated"):
        ballots.reduce("finding", [])


def test_agreement_calculation_and_one_category():
    rows = [("major", "major", ""), ("other_defect", "major", "major")]
    out = ballots.reduce("opportunity", rows)
    assert out["ac1"] == pytest.approx(3 / 7)
    assert ballots.reduce("finding", [("correct", "correct", "")] * 100)["ac1"] == 1


def prepare(folder):
    import hashlib
    import json

    def blob(text):
        raw = text.encode()
        key = hashlib.sha256(raw).hexdigest()
        (folder / "evidence" / key).write_bytes(raw)
        return key

    def write(name, obj):
        raw = json.dumps(obj).encode()
        (folder / name).write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    (folder / "evidence").mkdir()
    rubric = blob("separate fixed test rubric")
    subjects = [
        {
            "case": blob("case" + str(i)),
            "packet": blob("details" + str(i)),
            **{r: blob(r + str(i)) for r in ("a", "b", "resolver")},
        }
        for i in range(20)
    ]
    ids = [blob("reader" + str(i)) for i in range(3)]
    plan = dict(
        study=blob("previously frozen test population"),
        rubric=rubric,
        truth=None,
        phase="opportunity",
        reviewers=ids,
        rows=subjects,
    )
    ref = write("roster.json", plan)
    for role, who in zip(("a", "b", "resolver"), ids, strict=True):
        items = [
            dict(
                id=x[role],
                packet=x["packet"],
                rationale=blob("note" + role + str(i)),
                label="other_defect" if i == 0 and role == "a" else "major",
            )
            for i, x in enumerate(subjects)
            if role != "resolver" or i == 0
        ]
        write(
            role + ".json",
            dict(roster=ref, reviewer=who, votes=items[::-1] if role == "b" else items),
        )
    return ref


def test_reviewer_order_independent_but_not_provenance(tmp_path):
    report = ballots.inspect(tmp_path, prepare(tmp_path))
    assert report["complete"] and report["initial_disputes"] == 1
    assert report["human_provenance_verified"] is False and report["major_recall"] is None


@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "extra",
        "packet",
        "identity",
        "missing_evidence",
        "repeat_key",
        "hash",
        "resolver",
    ],
)
def test_no_selective_removal_or_reassignment(tmp_path, change):
    import json

    ref = prepare(tmp_path)
    p = tmp_path / ("resolver.json" if change == "resolver" else "a.json")
    data = json.loads(p.read_bytes())
    if change in ("missing", "resolver"):
        data["votes"].pop()
    elif change == "extra":
        data["votes"].append(data["votes"][0])
    elif change == "packet":
        data["votes"][0]["packet"] = data["votes"][1]["packet"]
    elif change == "identity":
        data["reviewer"] = json.loads((tmp_path / "b.json").read_bytes())["reviewer"]
    elif change == "missing_evidence":
        (tmp_path / "evidence" / data["votes"][0]["rationale"]).unlink()
    elif change == "hash":
        ref = "0" * 64
    raw = json.dumps(data)
    p.write_text(raw if change != "repeat_key" else '{"votes": [],' + raw[1:])
    with pytest.raises(ValueError):
        ballots.inspect(tmp_path, ref)


def test_finding_phase_cannot_start_without_frozen_truth(tmp_path):
    import hashlib
    import json

    prepare(tmp_path)
    path = tmp_path / "roster.json"
    data = json.loads(path.read_text())
    data["phase"] = "finding"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="digest"):
        ballots.inspect(tmp_path, hashlib.sha256(path.read_bytes()).hexdigest())


def test_evidence_must_be_the_exact_committed_bytes(tmp_path):
    import json

    plan = prepare(tmp_path)
    roster = json.loads((tmp_path / "roster.json").read_text())
    (tmp_path / "evidence" / roster["rows"][0]["packet"]).write_text("changed content")
    with pytest.raises(ValueError, match="changed evidence"):
        ballots.inspect(tmp_path, plan)
