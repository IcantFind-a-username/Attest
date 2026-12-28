"""Verify a complete client replay offline, then and only then read the forty labels."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from client_controls import neutral_source
from client_replay import (
    REPEATS,
    RUNS,
    Pair,
    read_pairs,
)
from container_pairing import ARMS, _digest, _git, _read_jsonl
from heldout_v2 import wilson
from mutation_recall import STUDY, classify

from attest.certification.intent import INTENT_POLICY_V61
from attest.certification.types import AcceptedReceipt
from attest.execution.container_adapter import CONTAINER_PROFILE
from attest.execution.provenance import KEY_RELATIVE, load_key
from attest.review.certify import certification_policy, certification_task
from attest.review.evidence import verify_bundle
from attest.review.probe import Observation, ProbeSpec, replay_test_body


def index_trials(plan: list[dict], rows: list[dict], digest: str) -> dict[tuple[str, int], dict]:
    """Neither deleting an abstention nor repeating a win is a complete run."""
    required = {(job["unit"], i) for job in plan for i in range(len(job["calls"]))}
    indexed = {(r["unit"], r["index"]): r for r in rows}
    if not required or len(indexed) != len(rows) or set(indexed) != required:
        raise ValueError("incomplete or duplicated trial inventory")
    if any(row["plan"] != digest for row in rows):
        raise ValueError("trial from a different plan")
    return indexed


def check_bundle_inventory(root: Path, rows: list[dict]) -> None:
    """A changed ledger may neither invent evidence nor suppress a control result."""
    listed = [r["bundle"] for r in rows if r["certification"] == "accepted"]
    actual = {
        str(f.parent.relative_to(root)) for f in root.glob("*/.attest/evidence/*/*/manifest.json")
    }
    if len(listed) != len(actual) or set(listed) != actual:
        raise ValueError("bundle inventory disagrees with the trial ledger")
    for row in rows:
        if row["certification"] != "accepted" and (row["receipt"] or row["bundle"]):
            raise ValueError("unaccounted evidence on a refused call")


def check_pair(pair: Pair, label: dict) -> None:
    """Validate the entire source delta, even when rebuilds have different commit dates."""
    site = label["mutation"]
    path = site["path"]
    if pair.base != label["tip"] or pair.library != label["library"]:
        raise ValueError("wrong sample or revision")
    if _git(pair.repo, "diff", "--name-only", pair.base, pair.head).splitlines() != [path]:
        raise ValueError("unexpected files in corpus pair")
    before = _git(pair.repo, "show", f"{pair.base}:{path}").splitlines(keepends=True)
    start = site["line"] - 1
    if site["kind"] == "boundary":
        lo, hi = site["span"]
        before[start] = before[start][:lo] + site["replacement"] + before[start][hi:]
    else:
        del before[start : site["end_line"]]
    if "".join(before) != _git(pair.repo, "show", f"{pair.head}:{path}"):
        raise ValueError("head differs from frozen mutation")


def verify_trial(root: Path, pair: Pair, job: dict, row: dict, site: dict) -> bool:
    """Verify both the seal and the association with this exact plan, call and case."""
    index = row["index"]
    expected = f"client-{root.name}-{pair.head[:12]}-{index}"
    directory = (root / row["bundle"]).resolve()
    expected_parent = root / pair.library / ".attest" / "evidence" / expected
    if directory.parent != expected_parent or expected != row["task"]:
        raise ValueError("wrong task or bundle directory")
    key = load_key(root / pair.library / KEY_RELATIVE)
    verified = verify_bundle(directory, key=key, require_seal=True)
    if not isinstance(verified, AcceptedReceipt):
        raise ValueError(f"bundle rejected for {expected}")
    policy = certification_policy(
        REPEATS, CONTAINER_PROFILE, intent_policy_version=INTENT_POLICY_V61
    )
    task = certification_task(
        task_id=expected,
        repository_id=pair.library,
        merge_base_sha=pair.base,
        head_sha=pair.head,
        diff_digest=job["diff"],
        policy_source_sha=pair.base,
        policy=policy,
        review_policy_digest=row["plan"],
    )
    if json.loads((directory / "task.json").read_text()) != asdict(task):
        raise ValueError("receipt not bound to this plan and pair")
    receipt = verified.receipt
    if (
        receipt.provenance_digest != row["receipt"]
        or receipt.executor_profile != CONTAINER_PROFILE
        or receipt.intent_policy_version != INTENT_POLICY_V61
        or len(receipt.head_runs) != REPEATS
        or len(receipt.base_runs) != REPEATS
        or receipt.contained_attempts
    ):
        raise ValueError("inconsistent receipt or execution settings")
    spec = ProbeSpec(**job["calls"][index]["spec"])
    record = row["observation"]
    replay = replay_test_body(spec, Observation(record["kind"], record["detail"]))
    if (
        record["recordings"] != REPEATS
        or (directory / "test_repro.py").read_text() != replay.rstrip("\n") + "\n"
    ):
        raise ValueError("replay differs from the planned call and base observation")
    intent = json.loads((directory / "intent.json").read_text())
    rows = [
        {"kind": "verification", "finding_id": receipt.candidate_id, "intent": intent},
        {"kind": "certification", "finding_id": receipt.candidate_id, "outcome": "accepted"},
    ]
    result, _ = classify(rows, "", site=(site["path"], site["line"]))
    return result == "certified"


def score_controls(root: Path, plan: list[dict], indexed: dict[tuple[str, int], dict]) -> dict:
    controls = _read_jsonl(root / "plan.jsonl")
    digest = _digest((root / "plan.jsonl").read_text())
    rows = [row for file in sorted(root.glob("*/trials.jsonl")) for row in _read_jsonl(file)]
    control_trials = index_trials(controls, rows, digest)
    check_bundle_inventory(root, rows)
    for case, control in zip(plan, controls, strict=True):
        if any(case[k] != control[k] for k in ("unit", "calls", "change")):
            raise ValueError("unmatched control plan")
        pair = Pair(**control["pair"])
        if pair.library != case["pair"]["library"] or pair.base != case["pair"]["base"]:
            raise ValueError("unmatched control base")
        if not re.fullmatch(r"[a-f0-9]{40}", pair.head):
            raise ValueError("invalid control revision")
        path = case["change"]["path"]
        base = _git(pair.repo, "show", f"{pair.base}:{path}")
        if (
            _git(pair.repo, "diff", "--name-only", pair.base, pair.head).splitlines() != [path]
            or neutral_source(base, case["change"]["line"])
            != _git(pair.repo, "show", f"{pair.head}:{path}")
            or control["diff"] != _digest(pair.diff())
        ):
            raise ValueError("control differs from a spacing edit")
    if any(row["image"] != indexed[k]["image"] for k, row in control_trials.items()):
        raise ValueError("controls used another image")
    alerts = {row["unit"] for row in rows if row["certification"] == "accepted"}
    reached = {
        r["unit"] for r in rows if "reached the changed lines and observed no" in r["reason"]
    }
    return {
        "plan_sha256": digest,
        "pairs": len(controls),
        "calls": len(rows),
        "with_same_observation": len(reached),
        "with_receipts": sorted(alerts),
    }


def score(root: Path, controls: Path | None = None) -> dict:
    plan = _read_jsonl(root / "plan.jsonl")
    digest = _digest((root / "plan.jsonl").read_text())
    pairs = read_pairs()
    jobs = {job["unit"]: job for job in plan}
    if len(jobs) != len(plan) or set(jobs) != set(pairs):
        raise ValueError("plan must account for all forty units exactly once")
    trials = [row for file in sorted(root.glob("*/trials.jsonl")) for row in _read_jsonl(file)]
    indexed = index_trials(plan, trials, digest)
    check_bundle_inventory(root, trials)
    if _digest((STUDY / "sample.jsonl").read_text()) != (
        "8abaab16f2ec1c1a147054190ce5615ab8769370bca262c64250086c2b831015"
    ):
        raise ValueError("sample digest changed")
    sample = _read_jsonl(STUDY / "sample.jsonl")
    if len(sample) != len(jobs) or {r["unit_id"] for r in sample} != set(jobs):
        raise ValueError("sample mismatch")
    reference = _read_jsonl(ARMS / "arm-C/trials-arm-C.jsonl")
    if len(reference) != len(jobs) or {r["unit_id"] for r in reference} != set(jobs):
        raise ValueError("baseline mismatch")
    prior = {r["unit_id"] for r in reference if r["certified"]}
    cases = []
    for label in sample:
        unit = label["unit_id"]
        pair, job = pairs[unit], jobs[unit]
        check_pair(pair, label)
        if asdict(pair) != job["pair"] or job["diff"] != _digest(pair.diff()):
            raise ValueError("wrong pair for this unit")
        accepted = []
        for i, call in enumerate(job["calls"]):
            row = indexed[unit, i]
            if row["certification"] == "accepted" and verify_trial(
                root, pair, job, row, label["mutation"]
            ):
                accepted.append({"index": i, "sources": call["sources"], "receipt": row["receipt"]})
        cases.append(
            {
                "unit": unit,
                "stratum": label["stratum"],
                "prior": unit in prior,
                "calls": len(job["calls"]),
                "accepted": accepted,
            }
        )
    found = {case["unit"] for case in cases if case["accepted"]}
    sources = Counter(
        name
        for case in cases
        for name in {s.partition(":")[0] for a in case["accepted"] for s in a["sources"]}
    )
    return {
        "controls": score_controls(controls, plan, indexed) if controls else None,
        "plan_sha256": digest,
        "intent": INTENT_POLICY_V61,
        "calls": len(trials),
        "receipts": sum(len(c["accepted"]) for c in cases),
        "cases": cases,
        "found": len(found),
        "total": len(sample),
        "misses": sorted(set(pairs) - found),
        "wilson95": wilson(len(found), len(sample)),
        "historical": len(prior),
        "gains": sorted(found - prior),
        "losses": sorted(prior - found),
        "sources_with_overlap": dict(sorted(sources.items())),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--controls", help="optional matched control run id")
    args = parser.parse_args()
    if not all(
        re.fullmatch("[a-z0-9][a-z0-9-]{0,31}", s)
        for s in (args.run_id, args.controls or args.run_id)
    ):
        parser.error("invalid run id")
    print(
        json.dumps(
            score(RUNS / args.run_id, RUNS / args.controls if args.controls else None), indent=2
        )
    )


if __name__ == "__main__":
    main()
