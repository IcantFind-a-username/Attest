"""Offline transfer audit of the fixed R-01 portfolio on the D-135 commit edges."""

from __future__ import annotations

import argparse
import json
import re
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

import client_replay as replay
from container_pairing import _append, _digest, _git, _read_jsonl
from runtime_contract_shadow import archive

from attest.review.intent import is_spec_file
from attest.review.ledger import Ledger
from attest.review.relation_shadow import run_relation_shadow

ROOT = replay.ROOT
INPUTS = ROOT / "benchmarks/attest-v2/runs"
CORPUS = ROOT / ".attest/corpora/real-forward-20261227"


PLANS = {
    "transfer": "c0d26139841b51ea05d0b1e5c91402eef71221457b6a2637df38b7e67e538e7d",
    "survival": "9cbc0e20c3a1bdff85b7992c06ff3b3b4d8e3b081a8556baf9d261f2f7f7f628",
}


def cohort(sample: str = "transfer") -> dict[replay.Pair, str]:
    """Discard test identities, subjects and repair links before planning."""
    if sample == "survival":
        source = INPUTS / "2026-09-05-g-null-001a-independent-population.json"
        controls = json.loads(source.read_text())["controls"]
        edges = {
            replay.Pair(c["repo"], c["base"], c["sha"]): "survival"
            for c in controls
            if c["qualified"]
        }
        if len(edges) != 68 or set(edges) & set(cohort()):
            raise ValueError("changed or overlapping control population")
        return edges
    if sample != "transfer":
        raise ValueError("unknown study")
    original = json.loads((INPUTS / "2026-09-05-forward-pairs.json").read_text())["pairs"]
    fixes = json.loads((INPUTS / "2026-09-07-forward-fix-plan.json").read_text())["units"]
    groups = {}
    for kind, rows in (("boundary", [r for r in original if r["resolved"]]), ("repair", fixes)):
        for row in rows:
            pair = replay.Pair(row["repo"].split("/")[-1], row["base"], row["head"])
            if not re.fullmatch(r"[a-z0-9-]+", pair.library) or not all(
                re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (pair.base, pair.head)
            ):
                raise ValueError("invalid edge")
            if groups.setdefault(pair, kind) != kind:
                raise ValueError("overlapping populations")
    if Counter(groups.values()) != {"boundary": 11, "repair": 13}:
        raise ValueError("incomplete population")
    return groups


def changes(repo: Path, pair: replay.Pair, tree: Path) -> list[replay.Change]:
    """Same coordinates as R-01, over all existing non-test Python files."""
    found = {}
    for part in re.split(r"(?m)^diff --git ", pair.diff(0, repo))[1:]:
        info = replay.parse_diff("diff --git " + part)
        for path in info.files:
            p = Path(path)
            if p.suffix != ".py" or p.is_absolute() or ".." in p.parts or is_spec_file(p):
                continue
            base = tree / path
            if not base.is_file() or base.resolve() != base:
                continue
            before = base.read_text()
            after = _git(repo, "show", f"{pair.head}:{path}")
            for a, b in re.findall(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", part, re.M):
                start, count = int(a), int(b or 1)
                line = min(start + (count == 0), len(after.splitlines()))
                if not line:
                    continue
                touched = range(start, start + count) if count else (max(1, start), line)
                names = replay.anchored_symbols(
                    base_source=before, head_source=after, changed_lines=tuple(touched)
                )
                found.setdefault((path, names), replay.Change(path, line, names))
    return list(found.values())


def plan_edge(pair: replay.Pair, prior: list[replay.Proposal]) -> dict:
    repo = CORPUS / pair.library / "repo"
    if not re.fullmatch(r"[a-z0-9-]+", pair.library) or not all(
        re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (pair.base, pair.head)
    ):
        raise ValueError("invalid edge")
    if repo.resolve() != repo or _git(repo, "rev-parse", pair.head + "^").strip() != pair.base:
        raise ValueError("not a direct first-parent edge")
    try:
        single = replay.locate(pair, repo)
    except (ValueError, RuntimeError):
        single = None
    jobs = []
    seen = set()
    with tempfile.TemporaryDirectory() as scratch:
        tree = Path(scratch).resolve() / "base"
        archive(repo, pair.base, tree)
        anchors = changes(repo, pair, tree)
        for change in anchors:
            job = replay.prepare_job(pair.head, pair, repo, tree, change, prior)
            keep = []
            for call in job["calls"]:
                key = (change.path, json.dumps(call["spec"], sort_keys=True), call["environment"])
                if key not in seen and len(seen) < replay.MAX_CALLS:
                    keep.append(call)
                    seen.add(key)
            if keep:
                jobs.append({**job, "calls": keep})
            if len(seen) >= replay.MAX_CALLS:
                break
    return {
        "pair": asdict(pair),
        "single": single is not None,
        "anchors": len(anchors),
        "jobs": jobs,
    }


def freeze(sample: str) -> None:
    groups = cohort(sample)
    folder = CORPUS / sample
    old = {key: replay.locate(p) for key, p in replay.read_pairs().items()}
    prior = replay.bank(old, replay.STUDY / "clients.jsonl")
    edges = []
    for pair in groups:
        item = plan_edge(pair, prior)
        print(
            pair.library,
            pair.head[:10],
            item["anchors"],
            sum(len(j["calls"]) for j in item["jobs"]),
            flush=True,
        )
        edges.append(item)
    data = "".join(json.dumps(e, sort_keys=True) + "\n" for e in edges)
    folder.mkdir(exist_ok=False)
    (folder / "plan.jsonl").write_text(data)
    print(_digest(data), flush=True)


def run(sample: str) -> None:
    groups = cohort(sample)
    folder = CORPUS / sample
    plan = folder / "plan.jsonl"
    digest = _digest(plan.read_text())
    if digest != PLANS[sample]:
        raise ValueError("changed study plan")
    items = _read_jsonl(plan)
    if [e["pair"] for e in items] != [asdict(p) for p in groups]:
        raise ValueError("edge population changed")
    (folder / "trials").mkdir(exist_ok=False)

    def library(name: str) -> None:
        repo = CORPUS / name / "repo"
        for item in items:
            edge = replay.Pair(**item["pair"])
            if edge.library != name or not item["jobs"]:
                continue
            with tempfile.TemporaryDirectory() as scratch:
                tree = Path(scratch) / "base"
                archive(repo, edge.base, tree)
                backend = replay.select_backend(tree, production=True, remaining_s=240)
            for n, job in enumerate(item["jobs"]):
                root = folder / "trials" / f"{edge.head[:12]}-{n}"
                (root / name).mkdir(parents=True, exist_ok=False)
                for index, call in enumerate(job["calls"]):
                    selected = backend
                    if call["environment"] == "musl":
                        image = replay.image_id("attest-observe-musl:1")
                        if not re.fullmatch("sha256:[0-9a-f]{64}", image):
                            raise ValueError("missing musl image")
                        img = replay.ContainerImage(image, image)
                        selected = replay.BackendSelection(
                            replay.ContainerAdapter(img), replay.CONTAINER_PROFILE, "musl", img
                        )
                    if selected.adapter is None:
                        row = {
                            "unit": edge.head,
                            "index": index,
                            "plan": digest,
                            "certification": "backend_unavailable",
                            "receipt": "",
                            "bundle": "",
                            "reason": selected.reason,
                        }
                    else:
                        row = replay.execute(root, digest, job, index, selected, repo)
                    _append(root / "trials.jsonl", row)
                    print(root.name, index, row["certification"], flush=True)

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(library, sorted({p.library for p in groups})))


def relations(sample: str) -> None:
    """Run D-284 unmodified. This never contributes a certified detection."""
    groups = cohort(sample)
    folder = CORPUS / sample / "relations"
    folder.mkdir(exist_ok=False)
    for edge in groups:
        result = run_relation_shadow(
            CORPUS / edge.library / "repo",
            task_id="forward-" + edge.head[:16],
            base_sha=edge.base,
            head_sha=edge.head,
            limits=replay.LIMITS,
            deadline=time.monotonic() + 600,
            ledger=Ledger(folder),
        )
        print(
            edge.head[:10],
            result["eligible_pairs"],
            result["lost_agreement"],
            result.get("reason", ""),
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "run", "relations"))
    parser.add_argument("sample", choices=("transfer", "survival"))
    args = parser.parse_args()
    {"freeze": freeze, "run": run, "relations": relations}[args.action](args.sample)
