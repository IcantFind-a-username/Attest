"""After the private replay, test identity and return to the exact earlier state."""

from __future__ import annotations

import argparse
import ast
import json
import time
from dataclasses import replace

import copy_audit as scan
import copy_state
import recovery_inputs as recovery
from container_pairing import _append, _digest, _git, _read_jsonl
from history_inputs import digest
from position_audit import identify
from transfer_replay import confirmed
from usage_audit import client

from attest.review.probe import probe_test_body
from attest.review.relation_shadow import Unobserved, _Experiment, _revision

REPORT = scan.source.t.ROOT / ".attest/copy-state/report.json"
OUTPUT = scan.HOME / "confirmation.jsonl"


def evaluate(execute):
    if digest(scan.PLAN) != scan.REGISTERED:
        raise ValueError("different selection")
    rows = json.loads(REPORT.read_bytes())
    if rows["plan"] != scan.REGISTERED:
        raise ValueError("different report")
    pairs, _, recovered = scan.population()
    expected = []
    if execute:
        OUTPUT.touch(exist_ok=False)
    for (p, repo), result, row in zip(
        pairs.items(), rows["edges"], _read_jsonl(scan.PLAN), strict=True
    ):
        if not result["observations"]:
            continue
        path = scan.HOME / "results" / (row["key"] + ".jsonl")
        if digest(path) != result["digest"]:
            raise ValueError("missing ledger")
        for probe, raw in zip(scan.recorded(p, repo, row), _read_jsonl(path), strict=True):
            obs = raw["observation"]
            if obs["outcome"] != "lost_agreement":
                continue
            if p not in recovered:
                raise ValueError("no repair available for this signal")
            jobs = [
                j
                for j, r in confirmed()
                if (j["lib"], r["base"], r["head"]) == (p.library, p.base, p.head)
            ]
            if not jobs:
                raise ValueError("missing repair")
            for job in jobs:
                source = recovery.HOME / p.library
                if _git(source, "rev-parse", job["head"] + "^").strip() != job["base"]:
                    raise ValueError("different parent")
                image = row["runtime"]["image"]
                adapter = client.ContainerAdapter(client.ContainerImage(image, image))
                exp = _Experiment(
                    source,
                    "copy-match-" + p.head[:12],
                    adapter,
                    client.LIMITS,
                    time.monotonic() + 300,
                    time.monotonic,
                )
                candidate = client.StoredCandidate(
                    "copy-match-" + p.head[:12],
                    client.Finding("Copy state", probe.path, probe.changed[0], "", ""),
                    0.0,
                    "shadow",
                    0.0,
                )
                for side, sha in (
                    ("base", p.base),
                    ("head", p.head),
                    ("parent", job["base"]),
                    ("fix", job["head"]),
                ):
                    code = _git(source, "show", sha + ":" + probe.path)
                    span = copy_state.span(copy_state.classes(ast.parse(code))[probe.symbol])
                    exact = replace(probe, base_body=span, head_body=span)
                    keys = [
                        dict(
                            phase=side,
                            arm=k,
                            revision=_digest(sha),
                            source=result["digest"],
                            test=test,
                            image=image,
                        )
                        for k, test in enumerate(identify(probe))
                    ]
                    expected.extend(keys)
                    if execute:
                        with _revision(source, sha) as tree:
                            for k, key in enumerate(keys):
                                record = dict(
                                    runs=0, context=obs["context"], test_digests=identify(probe)
                                )
                                try:
                                    spec = client.ReproSpec(probe_test_body(probe.probe(k)))
                                    value, lines = exp._repeat(
                                        candidate,
                                        exact,
                                        "base" if side == "base" else "head",
                                        k,
                                        sha,
                                        tree,
                                        spec,
                                        record,
                                    )
                                    answer = dict(
                                        kind=value.kind,
                                        detail=_digest(value.detail),
                                        changed=bool(lines) if side == "head" else None,
                                    )
                                except Unobserved as exc:
                                    answer = dict(
                                        kind="deferred", detail=None, changed=None, reason=str(exc)
                                    )
                                _append(OUTPUT, dict(**key, **answer, runs=record["runs"]))
    records = _read_jsonl(OUTPUT)
    for row, key in zip(records, expected, strict=True):
        if any(row[k] != v for k, v in key.items()):
            raise ValueError("different confirmation rows")
    matched = 0
    for start in range(0, len(records), 8):
        group = records[start : start + 8]
        if any(r["kind"] != "value" or r["runs"] != 3 for r in group):
            continue
        x, y, a, b, c, d, e, f = (r["detail"] for r in group)
        matched += int(
            x == y == a == c == e == f and b == d and b != a and group[3]["changed"] is True
        )
    print(
        json.dumps(
            dict(
                plan=scan.REGISTERED,
                matched_behavior=matched,
                observations=records,
                author_findings=0,
                precision=None,
                major_recall=None,
            ),
            sort_keys=True,
            indent=2,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "audit"))
    evaluate(parser.parse_args().action == "run")
