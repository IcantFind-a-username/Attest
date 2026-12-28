"""Combined development cohort. Freeze all requests before running any probes."""

from __future__ import annotations

import ast
import hashlib
import json
import re
import tempfile
import tomllib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

import callback_audit
import client_pair_audit
import usage_audit as traces
from client_score import check_bundle_inventory, index_trials, verify_trial
from container_pairing import _append, _digest, _git, _read_jsonl
from runtime_contract_shadow import archive
from usage_audit import CORPUS, client

from attest.review.relation_shadow import Unobserved

STUDY = client.ROOT / "benchmarks/studies/joint-policy"
ROOT = CORPUS / "joint-policy"
PLAN = ROOT / "plan.jsonl"
TRIALS = ROOT / "trials"
FROZEN_PLAN = "f71d48f2572c478b0b06fc33b16b3aa31f0519554bbb8e4f74e277a85d901cbd"
SOURCE = client.ROOT / ".attest/runtime-extra/abi/plan.jsonl"


def cohort():
    groups = traces.population()
    original_heads = {p.head for p in groups}
    extra = (STUDY / "additional.json").read_bytes()
    if (
        hashlib.sha256(extra).hexdigest()
        != "b8b2285a97d8f25bca1db5be8eb263eb53a384b952f227a0f2f25be6acd36a71"
    ):
        raise ValueError("unknown extra sample")
    for row in json.loads(extra):
        pair = client.Pair(**row)
        if pair.head in original_heads:
            raise ValueError("known extra head")
        groups[pair] = "additional"
    if len({p.head for p in groups}) != 220:
        raise ValueError("sample drift")
    return groups


def source(role):
    return "secondary" if role == "additional" else role


def wants_extra(tree: Path) -> bool:
    manifest, hook = tree / "pyproject.toml", tree / "conftest.py"
    if not manifest.is_file() or not hook.is_file():
        return False
    if manifest.resolve() != manifest or hook.resolve() != hook:
        raise ValueError("indirect input")
    data = tomllib.loads(manifest.read_text())
    groups = (
        data.get("dependency-groups", {}),
        data.get("project", {}).get("optional-dependencies", {}),
    )
    declared = any(
        isinstance(vals, list) and "hypothesis" in vals
        for group in groups
        for key, vals in group.items()
        if key == "tests" or key.startswith("tests-")
    )
    return declared and any(
        isinstance(n, ast.ImportFrom) and n.module == "hypothesis" and not n.level
        for n in ast.parse(hook.read_text()).body
    )


def runtime(tree: Path) -> dict:
    extended = wants_extra(tree)
    backend = client.select_backend(tree, production=True, remaining_s=240)
    if backend.adapter is None or not backend.image:
        return {"status": "base_unavailable"}
    parent = backend.image.digest
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", parent):
        raise ValueError("unpinned image")
    if not extended:
        return {"status": "base", "parent": parent, "image": parent}
    if (
        _digest(SOURCE.read_text())
        != "e0cba5615ebf468acf9c1d10e20479e080a5dbe9b3b2745f671c04f1ec1648ba"
    ):
        raise ValueError("supplemental image manifest drift")
    approved = {row["original"]: row["extended"] for row in _read_jsonl(SOURCE)}
    tag = "attest-extra-test-" + parent[7:23] + ":3"
    if parent not in approved or client.image_id(tag) != approved[parent]:
        return {"status": "extra_unavailable", "parent": parent}
    return {"status": "extra", "parent": parent, "image": approved[parent]}


def build(pair, folder):
    repo = folder / pair.library / "repo"
    first = traces.build(pair, folder)
    if first.get("refused"):
        return {"pair": asdict(pair), "jobs": [], "runtime": {"status": "archive_refusal"}}
    role = "secondary" if folder == CORPUS / "other" else "transfer"
    second, _ = client_pair_audit.plan(pair, role)
    jobs = first["jobs"] + second["jobs"]
    status = "none"
    proposals = callback_audit.new_pairs(repo, pair)
    try:
        cb = next(proposals, None)
    except Unobserved:
        cb = None
        status = "unavailable"
    finally:
        proposals.close()
    if cb:
        jobs.append(
            {
                "pair": asdict(pair),
                "diff": _digest(pair.diff(repo=repo)),
                "change": asdict(client.Change(cb.path, cb.changed[0], (cb.symbol,))),
                "calls": [asdict(client.Call(cb.probe(1), "default", ("base_callback",)))],
            }
        )
        status = "planned"
    unique = {}
    for job in jobs:
        (call,) = job["calls"]
        identity = job["change"]["path"], json.dumps(call["spec"], sort_keys=True)
        unique.setdefault(identity, job)
    if len(jobs) > 9:
        raise ValueError("request limit")
    selected = [{**job, "unit": f"joint-{pair.head}-{i}"} for i, job in enumerate(unique.values())]
    backend = {"status": "empty"}
    if selected:
        with tempfile.TemporaryDirectory() as directory:
            tree = Path(directory).resolve() / "base"
            archive(repo, pair.base, tree)
            backend = runtime(tree)
    return {
        "pair": asdict(pair),
        "jobs": selected,
        "runtime": backend,
        "duplicates": len(jobs) - len(selected),
        "client": second["status"],
        "callback": status,
        "clipped": first["clipped"] or second["clipped"],
    }


def freeze():
    ROOT.mkdir(exist_ok=False)
    for p, g in cohort().items():
        item = build(p, traces.location(source(g)))
        _append(PLAN, item)
        print(p.library, item["runtime"]["status"], len(item["jobs"]), flush=True)
    print(_digest(PLAN.read_text()))


def read(digest):
    if digest != FROZEN_PLAN:
        raise ValueError("not the registered plan")
    groups = cohort()
    rows = _read_jsonl(PLAN)
    if _digest(PLAN.read_text()) != digest or [r["pair"] for r in rows] != [
        asdict(p) for p in groups
    ]:
        raise ValueError("changed input plan")
    seen = set()
    for record in rows:
        for job in record["jobs"]:
            if job["pair"] != record["pair"] or job["unit"] in seen or len(job["calls"]) != 1:
                raise ValueError("job association")
            seen.add(job["unit"])
    if not seen:
        raise ValueError("empty call population")
    return rows


def run(digest):
    rows = read(digest)
    groups = cohort()
    TRIALS.mkdir(exist_ok=False)

    def one_library(name):
        for row in rows:
            if row["pair"]["library"] != name or not row["jobs"]:
                continue
            pair = client.Pair(**row["pair"])
            repo = traces.location(source(groups[pair])) / name / "repo"
            if (
                repo.resolve() != repo
                or _git(repo, "rev-parse", pair.head + "^").strip() != pair.base
            ):
                raise ValueError("revision drift")
            diff = _digest(pair.diff(repo=repo))
            image = row["runtime"].get("image")
            if image:
                pinned = client.ContainerImage(image, image)
                backend = client.BackendSelection(
                    client.ContainerAdapter(pinned), client.CONTAINER_PROFILE, "joint", pinned
                )
            for job in row["jobs"]:
                if job["diff"] != diff:
                    raise ValueError("changed diff")
                root = TRIALS / job["unit"]
                (root / name).mkdir(parents=True, exist_ok=False)
                if image:
                    t = client.execute(root, digest, job, 0, backend, repo)
                else:
                    t = dict(
                        unit=job["unit"],
                        index=0,
                        plan=digest,
                        certification="backend_unavailable",
                        receipt="",
                        bundle="",
                    )
                _append(root / "trials.jsonl", t)
                print(name, t["certification"], flush=True)
                if t["certification"] == "accepted":
                    verify_trial(root, pair, job, t, job["change"])

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(one_library, sorted({p.library for p in groups})))


def reason(t):
    status = t["certification"]
    if status in ("accepted", "refused", "backend_unavailable"):
        return status
    if status != "not_attempted":
        raise ValueError("unknown state")
    labels = {
        "no difference": "same",
        "intent stated": "intent_stated",
        "intent unknown": "intent_unknown",
        "nothing usable": "unusable_base",
        "did not reach": "missed_line",
        "could not be executed": "unusable_head",
        "absent from head": "missing_symbol",
        "binding:": "unbound",
        "raised only a warning": "warning",
    }
    return next((v for k, v in labels.items() if k in t["reason"]), "other_defer")


def audit(digest):
    groups = cohort()
    rows = read(digest)
    expected = {TRIALS / j["unit"] for r in rows for j in r["jobs"]}
    if expected != set(TRIALS.iterdir()):
        raise ValueError("incorrect trial inventory")
    edges = []
    for p, row in zip(groups, rows, strict=True):
        results = []
        for job in row["jobs"]:
            root = TRIALS / job["unit"]
            trial = _read_jsonl(root / "trials.jsonl")
            index_trials([job], trial, digest)
            check_bundle_inventory(root, trial)
            t = trial[0]
            if t.get("image") != row["runtime"].get("image") or bool(t.get("image")) == (
                t["certification"] == "backend_unavailable"
            ):
                raise ValueError("image drift")
            if t["certification"] == "accepted":
                verify_trial(root, p, job, t, job["change"])
            results.append(
                dict(
                    basis=job["calls"][0]["sources"][0],
                    status=reason(t),
                    sealed=t["receipt"],
                    elapsed=t.get("seconds"),
                    base=t.get("base", []),
                    head=t.get("head", []),
                )
            )
        edges.append(
            dict(
                role=groups[p],
                library=p.library,
                key=_digest(p.head),
                runtime=row["runtime"],
                results=results,
            )
        )
    totals = {}
    for role in sorted(set(groups.values())):
        selected = [r for r in edges if r["role"] == role]
        outcomes = [o for r in selected for o in r["results"]]
        totals[role] = dict(
            edges=len(selected),
            planned=sum(bool(r["results"]) for r in selected),
            calls=len(outcomes),
            accepted_edges=sum(any(o["sealed"] for o in r["results"]) for r in selected),
            runtime=Counter(r["runtime"]["status"] for r in selected),
            reasons=Counter(o["status"] for o in outcomes),
        )
    return dict(plan=digest, totals=totals, precision=None, major_recall=None, edges=edges)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["freeze", "run", "audit"])
    parser.add_argument("--digest", default="")
    a = parser.parse_args()
    if a.action == "freeze":
        freeze()
    elif a.action == "run":
        run(a.digest)
    else:
        print(json.dumps(audit(a.digest), indent=2, sort_keys=True))
