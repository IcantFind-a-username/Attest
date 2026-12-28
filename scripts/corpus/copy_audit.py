"""Freeze all requests for testing state retention on deep copies."""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import copy_state
import joint_policy as j
import sequence_audit as source
import shallow_inputs
from container_pairing import _append, _digest, _git, _read_jsonl
from history_inputs import digest
from history_oracles import load
from maintenance_nodes import OUTSIDE
from position_audit import identify
from usage_audit import CORPUS, client

from attest.review.diffs import parse_diff, resolve_merge_base
from attest.review.relation_shadow import MAX_FILES, MAX_SOURCE, Unobserved, _Experiment, _revision
from attest.review.relation_shadow import _git as blob
from attest.review.relations import _module

HOME = CORPUS / "copy-state"
PLAN = HOME / "requests.jsonl"
LEDGER = "48abf266b4d9f8b146bf4d4da51df22f50e3a2d7a168a31c36855a6f966bb695"
REGISTERED = "36e54ad5d21dc76bae2c8339fe322954ac87bf6bb470010444b0200cda014bb4"


def population():
    pairs, groups, recovered = source.population()
    folder = source.t.WORK.parent / "shallow-inputs-full"
    if digest(folder / "membership.json") != LEDGER:
        raise ValueError("unknown inputs")
    rows = load(folder / "membership.json")
    if {client.Pair(**r["pair"]) for r in rows} != recovered or len(rows) != 7:
        raise ValueError("input set drift")
    for i, row in enumerate(rows):
        p = client.Pair(**row["pair"])
        if not row["commits"]:
            raise ValueError("missing projection")
        pairs[p] = folder / str(i)
    return pairs, groups, recovered


def build(p, repo, prepare):
    row = dict(key=_digest(p.head), skipped=0, errors=0, clipped=False, requests=[], runtime=None)

    def done(state, out=()):
        return dict(row, state=state), out

    if p.library == "itsdangerous" or any(
        OUTSIDE.search(f) for f in _git(repo, "diff", "--name-only", p.base, p.head).splitlines()
    ):
        return done("scope")
    if resolve_merge_base(repo, p.base, p.head) != p.base:
        return done("no_base")
    raw = blob(
        repo,
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "-U0",
        p.base,
        p.head,
        "--",
        "*.py",
    )
    patch = parse_diff(raw.decode("utf-8", "replace"))
    paths = sorted(p for p in patch.added_lines.keys() - patch.new_files if _module(p))
    row["skipped"] = max(len(paths) - MAX_FILES, 0)
    sites = []
    for path in paths[:MAX_FILES]:
        old, new = [blob(repo, "cat-file", "blob", rev + ":" + path) for rev in (p.base, p.head)]
        if max(len(old), len(new)) > MAX_SOURCE:
            row["skipped"] += 1
            continue
        try:
            sites.extend(
                copy_state.sites(path, old.decode(), new.decode(), patch.added_lines[path])
            )
        except (RecursionError, ValueError):
            row["errors"] += 1
    if not sites:
        return done("no_hook")
    try:
        with _revision(repo, p.base) as tree:
            probes, limited, errors = copy_state.candidates(tree, sites)
            row["clipped"] = limited
            row["errors"] += errors
            if not probes:
                return done("no_client")
            row["requests"] = [identify(q) for q in probes]
            if prepare:
                row["runtime"] = j.runtime(tree)
            return done("proposed", probes)
    except Unobserved as exc:
        return done(str(exc))


def freeze():
    HOME.mkdir(exist_ok=False)
    pairs, _, _ = population()

    def library(name):
        return {p: build(p, r, True)[0] for p, r in pairs.items() if p.library == name}

    with ThreadPoolExecutor(3) as pool:
        rows = {
            p: r
            for group in pool.map(library, sorted({p.library for p in pairs}))
            for p, r in group.items()
        }
    for p in pairs:
        _append(PLAN, rows[p])
    print(
        digest(PLAN),
        Counter(r["state"] for r in rows.values()),
        sum(len(r["requests"]) for r in rows.values()),
    )


def recorded(p, repo, row):
    checked, probes = build(p, repo, False)
    if dict(row, runtime=None) != checked or len(probes) > 2:
        raise ValueError("different requests")
    return probes


def run(execute):
    if digest(PLAN) != REGISTERED:
        raise ValueError("plan drift")
    pairs, groups, recovered = population()
    target = HOME / "results"
    if execute:
        target.mkdir(exist_ok=False)
    out = []
    files = set()
    for (p, repo), row in zip(pairs.items(), _read_jsonl(PLAN), strict=True):
        if row["key"] != _digest(p.head):
            raise ValueError("unknown request")
        result = dict(**row, role=groups.get(p), recovered=p in recovered, observations=[])
        out.append(result)
        if not row["requests"]:
            continue
        probes = recorded(p, repo, row)
        image = row["runtime"].get("image")
        path = target / (row["key"] + ".jsonl")
        files.add(path)
        if execute:
            if image:
                adapter = client.ContainerAdapter(client.ContainerImage(image, image))
                with _revision(repo, p.base) as left, _revision(repo, p.head) as right:
                    exp = _Experiment(
                        repo,
                        "copy-" + p.head[:12],
                        adapter,
                        client.LIMITS,
                        time.monotonic() + 300,
                        time.monotonic,
                    )
                    for q in probes:
                        obs = exp.measure(q, ((p.base, left), (p.head, right)))
                        _append(path, dict(plan=REGISTERED, image=image, observation=obs))
            else:
                for q in probes:
                    obs = dict(
                        outcome="deferred", reason="no_runtime", runs=0, test_digests=identify(q)
                    )
                    _append(path, dict(plan=REGISTERED, image=None, observation=obs))
        for probe, line in zip(probes, _read_jsonl(path), strict=True):
            obs = line["observation"]
            if (
                line["plan"] != REGISTERED
                or line["image"] != image
                or obs.get("calls")
                or obs["test_digests"] != identify(probe)
            ):
                raise ValueError("different result")
            if obs["outcome"] != "deferred" and (
                not image
                or obs["runs"] != 12
                or obs["base"] != ["value", "value"]
                or not obs["context"]
                or not any(obs["executed_change"])
            ):
                raise ValueError("incomplete observation")
            result["observations"].append(
                {
                    k: obs.get(k)
                    for k in ("outcome", "reason", "base", "head", "runs", "executed_change")
                }
            )
        result["digest"] = digest(path)
    if files != set(target.iterdir()):
        raise ValueError("trial inventory mismatch")
    print(
        json.dumps(
            dict(
                plan=REGISTERED,
                changes=len(out),
                stages=Counter(r["state"] for r in out),
                outcomes=Counter(o["outcome"] for r in out for o in r["observations"]),
                edges=out,
                major_recall=None,
                precision=None,
            ),
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "run", "audit"))
    command = parser.parse_args().action
    if command == "freeze":
        shallow_inputs.inspect(False)
        freeze()
    else:
        run(command == "run")
