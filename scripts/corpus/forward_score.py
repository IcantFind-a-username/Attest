"""Offline accounting. No inferred intent, precision or semantic credit for a receipt."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from client_score import check_bundle_inventory, index_trials, verify_trial
from container_pairing import _digest, _read_jsonl
from forward_oracles import DATA, same_node
from forward_replay import CORPUS, PLANS, cohort


def labels(folder: Path, *repeats: Path) -> dict:
    """Recompute four-way agreement without consulting any product output."""
    records = [json.loads((f / "truth.json").read_text()) for f in (folder, *repeats)]
    if len({r["image"] for r in records}) != 1:
        raise ValueError("different reference images")
    data = records[0]
    edges = [r for r in json.loads(DATA.read_text())["pairs"] if r["resolved"]]
    parents = {p.head: p.base for p, role in cohort().items() if role == "repair"}
    if len(edges) != 13 or len(set(x["fix"] for x in edges)) != 13:
        raise ValueError("changed reference rows")
    matches = []
    for source, *attempts in zip(edges, *(r["cases"] for r in records), strict=True):
        item = attempts[0]
        if (
            item["library"] != source["repo"]
            or any(item[k] != source[k] for k in ("base", "head", "fix"))
            or item["parent"] != parents[source["fix"]]
            or [node.split("::", 1)[1] for node in item["targets"]] != source["nodes"]
            or any(n.split("::", 1)[0] not in source["test_files"] for n in item["targets"])
        ):
            raise ValueError("reference changed")
        common = set(item["targets"])
        for attempt in attempts:
            if any(
                attempt[k] != item[k]
                for k in ("targets", "head", "base", "fix", "parent", "library")
            ):
                raise ValueError("different node or revision between rounds")
            nodes = [n for n in attempt["targets"] if same_node(attempt["trace"], n)]
            if nodes != attempt["matches"]:
                raise ValueError("recorded node verdict changed")
            common.intersection_update(nodes)
        warnings = sum(
            all(
                "Warning:" in a["trace"][s]["rows"][n].get("failure", "")
                for a in attempts
                for s in ("head", "parent")
            )
            for n in common
        )
        matches.append(
            {
                "head": item["head"],
                "fix": item["fix"],
                "nodes": len(common),
                "total": len(item["targets"]),
                "warning_failures": warnings,
            }
        )
    return {
        "image": data["image"],
        "rounds": len(records),
        "matched_nodes": sum(r["nodes"] for r in matches),
        "total_nodes": sum(r["total"] for r in matches),
        "matched_edges": len({r["head"] for r in matches if r["nodes"]}),
        "matched_fixes": sum(bool(r["nodes"]) for r in matches),
        "rows": matches,
    }


def category(row: dict) -> str:
    if row["certification"] not in {"accepted", "refused", "not_attempted", "backend_unavailable"}:
        raise ValueError("unknown trial status")
    if row["certification"] != "not_attempted":
        return row["certification"]
    reasons = {
        "reached the changed lines and observed no difference": "same",
        "recorded nothing usable on the merge base": "unusable_base",
        "did not reach the changed lines": "missed_lines",
        "raised only a warning on the head revision": "warning",
    }
    for reason, key in reasons.items():
        if reason in row["reason"]:
            return key
    raise ValueError("unclassified abstention")


def edge_audit(sample: str, root: Path) -> list[dict]:
    groups = cohort(sample)
    plan = root / "plan.jsonl"
    digest = _digest(plan.read_text())
    if digest != PLANS[sample]:
        raise ValueError("changed study plan")
    relations = _read_jsonl(root / "relations/.attest/ledger.jsonl")
    expected = set()
    results = []
    for pair, item, shadow in zip(groups, _read_jsonl(plan), relations, strict=True):
        if asdict(pair) != item["pair"] or (pair.base, pair.head) != (
            shadow["base_sha"],
            shadow["head_sha"],
        ):
            raise ValueError("unexpected edge")
        if shadow["eligible_pairs"] is None or shadow.get("unattempted") != 0:
            raise ValueError("missing relation plan or attempt")
        if shadow["eligible_pairs"] != len(shadow["observations"]) or shadow[
            "lost_agreement"
        ] != sum(o["outcome"] == "lost_agreement" for o in shadow["observations"]):
            raise ValueError("missing relation observation")
        outcomes: Counter[str] = Counter()
        for n, job in enumerate(item["jobs"]):
            folder = root / "trials" / f"{pair.head[:12]}-{n}"
            expected.add(folder)
            trials = _read_jsonl(folder / "trials.jsonl")
            index_trials([job], trials, digest)
            check_bundle_inventory(folder, trials)
            for trial in trials:
                if trial["certification"] == "accepted":
                    # This checks the seal and exact task. Never translate a line hit into truth.
                    verify_trial(folder, pair, job, trial, job["change"])
                outcomes[category(trial)] += 1
        results.append(
            {
                "population": groups[pair],
                **item["pair"],
                "single_hunk_supported": item["single"],
                "anchors": item["anchors"],
                "calls": outcomes.total(),
                "results": dict(outcomes),
                "relation_pairs": shadow["eligible_pairs"],
                "relation_lost": shadow["lost_agreement"],
                "relations": [o.get("reason") or o["outcome"] for o in shadow["observations"]],
            }
        )
    if set((root / "trials").iterdir()) != expected:
        raise ValueError("unaccounted trials")
    return results


def summarize(rows: list[dict]) -> dict:
    counts: Counter[str] = Counter()
    for row in rows:
        counts.update(row["results"])
    if any(row["calls"] != sum(row["results"].values()) for row in rows):
        raise ValueError("missing observation")
    receipts = counts["accepted"]
    return {
        "edges": len(rows),
        "repositories": len({r["library"] for r in rows}),
        "original_shape": sum(r["single_hunk_supported"] for r in rows),
        "with_calls": sum(r["calls"] > 0 for r in rows),
        "with_unchanged_result": sum("same" in r["results"] for r in rows),
        "calls": counts.total(),
        "results": dict(counts),
        "receipts": receipts,
        "relation_pairs": sum(r["relation_pairs"] for r in rows),
        "lost_agreement": sum(r["relation_lost"] for r in rows),
        "precision": None,
        "precision_status": "requires_independent_adjudication" if receipts else "no_alerts",
    }


def report() -> dict:
    refs = {
        "ignore": labels(CORPUS / "oracles"),
        "project": labels(
            CORPUS / "oracles-project", CORPUS / "oracles-project-2", CORPUS / "oracles-project-3"
        ),
    }
    rows = [r for sample in PLANS for r in edge_audit(sample, CORPUS / sample)]
    totals = {
        g: summarize([r for r in rows if r["population"] == g])
        for g in ("boundary", "repair", "survival")
    }
    return {
        "schema": "attest.forward-audit.v1",
        "scope": "retrospective portfolio transfer, not full review or prospective traffic",
        "plan_sha256": PLANS,
        "labels": refs,
        "totals": totals,
        "rows": rows,
    }


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True, indent=2))
