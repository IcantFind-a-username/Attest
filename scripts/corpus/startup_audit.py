"""Check the complete, paired startup inventory. Successful startup is never a finding."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

from container_pairing import _digest, _read_jsonl

REPO = Path(__file__).resolve().parents[2]
ROOT = REPO / ".attest/runtime-extra"
FROZEN = {
    ".": "617498cb438a1afd962aaa556031d0fc640e8012dd6aaa4da06bc521733be53a",
    "corrected": "1806efe4557e742d113fa7e822081319d483b269a6e2959f7a4356affbaabdb6",
    "abi": "e0cba5615ebf468acf9c1d10e20479e080a5dbe9b3b2745f671c04f1ec1648ba",
}


def audit() -> dict:
    ident = None
    arms = []
    wheels = json.loads((REPO / "benchmarks/studies/runtime-extra/wheelhouse.json").read_text())
    packages = ROOT / "abi/wheelhouse"
    if set(wheels) != {p.name for p in packages.iterdir()} or len(wheels) != 3:
        raise ValueError("incomplete wheels")
    for filename, digest in wheels.items():
        path = packages / filename
        if path.resolve() != path or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("wheel drift")
    for arm, digest in FROZEN.items():
        file = ROOT / arm / "plan.jsonl"
        if _digest(file.read_text()) != digest:
            raise ValueError("plan drift")
        plan = _read_jsonl(file)
        fixed = [(p["sha"], p["original"], p["test"]) for p in plan]
        if ident is None:
            ident = fixed
        if fixed != ident or len({t[0] for t in fixed}) != 4 or len(fixed) != 4:
            raise ValueError("changed sample")
        expected = [
            (item["sha"], side, item[side]) for item in plan for side in ("original", "extended")
        ]
        records = _read_jsonl(ROOT / arm / "sentinel/rows.jsonl")
        if expected != [(r["sha"], r["side"], r["image"]) for r in records]:
            raise ValueError("missing or extra startup")
        passing = Counter()
        for r in records:
            if r["fresh"] is not True or r["network_blocked"] is not True:
                raise ValueError("unexpected execution")
            if (r["code"], r["outcome"], r["node"]) == (
                0,
                "not_reproduced",
                "test_repro.py::test_ready",
            ):
                passing[r["side"]] += 1
            elif (r["code"], r["outcome"], r["node"]) != (4, "deferred", ""):
                raise ValueError("unclassified result")
        arms.append(
            dict(
                arm=arm,
                plan=digest,
                original=passing["original"],
                extended=passing["extended"],
                records=records,
            )
        )
    return dict(arms=arms, revisions=4, behavioral_trials=0, precision=None, recall=None)


if __name__ == "__main__":
    print(json.dumps(audit(), sort_keys=True, indent=2))
