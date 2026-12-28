"""Accounting for unavailable archives, unattempted calls, and extra trials."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "corpus"))

import usage_audit as audit  # noqa: E402


def test_every_edge_and_call_survives_the_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pairs = [audit.client.Pair("lib", "a" * 40, str(i) * 40) for i in range(3)]
    groups = dict.fromkeys(pairs, "secondary")
    monkeypatch.setattr(audit, "population", lambda: groups)
    monkeypatch.setattr(audit, "PLAN", tmp_path / "plan")
    monkeypatch.setattr(audit, "TRIALS", tmp_path / "trials")
    for n, pair in enumerate(pairs):
        row = {"pair": asdict(pair), "clipped": False, "unreadable": 0, "jobs": []}
        if n == 0:
            row["refused"] = "archive"
        elif n == 1:
            row["jobs"] = [{"unit": "a", "calls": [{"sources": ["base_property"]}]}]
        audit._append(audit.PLAN, row)
    digest = audit._digest(audit.PLAN.read_text())
    with pytest.raises(ValueError, match="plan or sample drift"):
        audit.read("bad")
    trial = {
        "unit": "a",
        "index": 0,
        "plan": digest,
        "certification": "backend_unavailable",
        "receipt": "",
        "bundle": "",
    }
    file = audit.TRIALS / "a" / "trials.jsonl"
    audit._append(file, trial)
    report = audit.audit(digest)
    assert report["edges"][0]["refused"] == "archive"
    assert report["totals"]["secondary"] == dict(
        edges=3, planned=1, prior=0, sealed_edges=0, states={"backend_unavailable": 1}, calls=1
    )
    assert "precision" not in json.dumps(report)
    audit._append(file, trial)
    with pytest.raises(ValueError, match="incomplete or duplicated"):
        audit.audit(digest)
    (audit.TRIALS / "extra").mkdir()
    with pytest.raises(ValueError, match="directory drift"):
        audit.audit(digest)
