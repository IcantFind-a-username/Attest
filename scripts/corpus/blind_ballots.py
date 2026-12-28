"""Check two independent human ballots inside the controller. No product verdict."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from fractions import Fraction
from pathlib import Path

LABELS = {
    "opportunity": ("major", "other_defect", "no_defect", "unresolved"),
    "finding": ("correct", "wrong", "redundant", "unresolved"),
}


def needs_resolution(left: str, right: str) -> bool:
    return left != right or left == "unresolved"


def reduce(phase: str, rows: list[tuple[str, str, str]]) -> dict:
    """Compute reliability before resolution, without floating-point threshold rounding."""
    labels = LABELS[phase]
    n = len(rows)
    if not n:
        raise ValueError("no rated rows")
    votes: Counter[str] = Counter()
    final: Counter[str] = Counter()
    disputes = matches = 0
    for a, b, decision in rows:
        if a not in labels or b not in labels or decision not in (*labels, ""):
            raise ValueError("unknown label")
        if decision and not needs_resolution(a, b):
            raise ValueError("attempted to override agreement")
        votes.update([a, b])
        matches += int(a == b)
        if needs_resolution(a, b):
            disputes += 1
            final[decision or "unresolved"] += 1
        else:
            final[a] += 1
    marginal = [Fraction(votes[name], 2 * n) for name in labels]
    chance = sum(p * (1 - p) for p in marginal) / (len(labels) - 1)
    observed = Fraction(matches, n)
    ac1 = (observed - chance) / (1 - chance)
    reliable = ac1 >= Fraction(7, 10) and disputes * 20 <= n
    return dict(
        phase=phase,
        n=n,
        agreement=float(observed),
        ac1=float(ac1),
        initial_disputes=disputes,
        unresolved=final["unresolved"],
        final=dict(sorted(final.items())),
        process_reliable=reliable,
        complete=bool(reliable and not final["unresolved"]),
        precision=None,
        major_recall=None,
    )


def _unique(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("duplicate key")
        out[k] = v
    return out


def _fields(obj, keys):
    if type(obj) is not dict or set(obj) != set(keys):
        raise ValueError("wrong record fields")


def _hex(token):
    if not isinstance(token, str) or not re.fullmatch("[a-f0-9]{64}", token):
        raise ValueError("expected digest or opaque identifier")
    return token


def _read(root, path):
    ref = root / path
    if ref.resolve() != ref or not ref.is_file() or ref.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("missing, indirect or oversized private artifact")
    data = ref.read_bytes()
    if not data.strip():
        raise ValueError("empty artifact")
    return data, hashlib.sha256(data).hexdigest()


def _evidence(root, digest):
    if _read(root, Path("evidence") / _hex(digest))[1] != digest:
        raise ValueError("changed evidence")


def _json(root, name):
    raw, digest = _read(root, Path(name))
    return json.loads(raw, object_pairs_hook=_unique), digest


def inspect(root: Path, freeze: str) -> dict:
    """Audit order-independent ballots using the independently committed roster hash."""
    root = root.resolve(strict=True)
    plan, commitment = _json(root, "roster.json")
    if commitment != _hex(freeze):
        raise ValueError("different preregistration")
    _fields(plan, ("phase", "study", "rubric", "truth", "reviewers", "rows"))
    phase = plan["phase"]
    if phase not in LABELS:
        raise ValueError("unknown phase")
    for key in ("study", "rubric"):
        _evidence(root, plan[key])
    if phase == "finding":
        _evidence(root, plan["truth"])
    elif plan["truth"] is not None:
        raise ValueError("truth must be established before claims")
    reviewers = plan["reviewers"]
    if (
        not isinstance(reviewers, list)
        or len(reviewers) != 3
        or len({_hex(r) for r in reviewers}) != 3
    ):
        raise ValueError("three distinct identities required")
    roster = plan["rows"]
    if not isinstance(roster, list) or not roster:
        raise ValueError("empty frozen roster")
    identifiers = set()
    for row in roster:
        _fields(row, ("case", "a", "b", "resolver", "packet"))
        _evidence(root, row["packet"])
        for key in ("case", "a", "b", "resolver"):
            label = _hex(row[key])
            if label in identifiers:
                raise ValueError("duplicate or cross-linked vote identifier")
            identifiers.add(label)
    by_role = {}
    manifests = {}
    for role, reviewer in zip(("a", "b", "resolver"), reviewers, strict=True):
        report, manifests[role] = _json(root, role + ".json")
        _fields(report, ("roster", "reviewer", "votes"))
        if report["roster"] != freeze or report["reviewer"] != reviewer:
            raise ValueError("wrong roster or reviewer")
        if not isinstance(report["votes"], list):
            raise ValueError("wrong ballot type")
        votes = {}
        for item in report["votes"]:
            _fields(item, ("id", "label", "packet", "rationale"))
            token = _hex(item["id"])
            if token in votes or item["label"] not in LABELS[phase]:
                raise ValueError("duplicate vote or wrong rubric")
            _evidence(root, item["rationale"])
            votes[token] = item
        if role != "resolver" and set(votes) != {r[role] for r in roster}:
            raise ValueError("incomplete or cross-linked vote")
        by_role[role] = votes
    rows = []
    expected = set()
    for r in roster:
        left = by_role["a"][r["a"]]
        right = by_role["b"][r["b"]]
        resolution = by_role["resolver"].get(r["resolver"])
        if any(v["packet"] != r["packet"] for v in (left, right, resolution) if v):
            raise ValueError("vote addresses another packet")
        if needs_resolution(left["label"], right["label"]):
            expected.add(r["resolver"])
        rows.append((left["label"], right["label"], resolution["label"] if resolution else ""))
    if expected != set(by_role["resolver"]):
        raise ValueError("resolver must address every disputed row and only those rows")
    return {
        **reduce(phase, rows),
        "roster": commitment,
        "ballots": manifests,
        "human_provenance_verified": False,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--roster", required=True)
    args = parser.parse_args()
    print(json.dumps(inspect(args.root, args.roster), sort_keys=True, indent=2))
