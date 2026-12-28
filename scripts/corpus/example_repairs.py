"""Score only. Replay previously fixed tests on the upstream repair edge, without publishing."""

from __future__ import annotations

import argparse
import json
import re

import client_replay as client
from container_pairing import _append, _digest, _read_jsonl
from example_audit import CORPUS, audit, population, read_plan

from attest.review.executor import execute_repro
from attest.review.probe import Observation, ProbeSpec, replay_test_body
from attest.review.relation_shadow import _revision


def check(digest: str, execute: bool) -> list[dict]:
    folder = CORPUS / "iterable-examples"
    output = folder / "fix-checks" / "checks.jsonl"
    groups = population()
    cases = audit(digest, CORPUS, groups)["edges"]
    plans = read_plan(digest, folder, groups)
    labels = json.loads((CORPUS / "oracles-project/truth.json").read_text())["cases"]
    if execute:
        output.parent.mkdir(exist_ok=False)
    expected = []
    for case, plan in zip(cases, plans, strict=True):
        if case["role"] != "boundary":
            continue
        for obs, item in zip(case["details"], plan["planned"], strict=True):
            if obs["shadow"] != "lost_agreement" or "job" not in item:
                continue
            job = item["job"]
            root = folder / "trials" / job["unit"]
            (trial,) = _read_jsonl(root / "trials.jsonl")
            record = trial["observation"]
            spec = ProbeSpec(**job["calls"][0]["spec"])
            test = replay_test_body(spec, Observation(record["kind"], record["detail"]))
            if (
                trial["bundle"]
                and (root / trial["bundle"] / "test_repro.py").read_text()
                != test.rstrip("\n") + "\n"
            ):
                raise ValueError("different test from sealed bundle")
            image = trial["image"]
            if not re.fullmatch("sha256:[0-9a-f]{64}", image):
                raise ValueError("unidentified image")
            repo = CORPUS / case["library"] / "repo"
            adapter = client.ContainerAdapter(client.ContainerImage(image, image))
            candidate = client.StoredCandidate(
                "verify-" + case["head"][:12],
                client.Finding("Compare fixed call", obs["path"], job["change"]["line"], "", ""),
                0.0,
                "shadow",
                0.0,
            )
            for fix in labels:
                if fix["head"] != case["head"]:
                    continue
                for role in ("parent", "fix"):
                    sha = fix[role]
                    if not re.fullmatch("[0-9a-f]{40}", sha):
                        raise ValueError("invalid reference")
                    wanted = [
                        dict(
                            head=case["head"],
                            sha=sha,
                            role=role,
                            repeat=i,
                            test=_digest(test),
                            image=image,
                        )
                        for i in range(3)
                    ]
                    expected.extend(wanted)
                    if not execute:
                        continue
                    with _revision(repo, sha) as tree:
                        for entry in wanted:
                            result = execute_repro(
                                repo,
                                candidate,
                                client.ReproSpec(test),
                                client.LIMITS,
                                tree=tree,
                                run_label=f"{role}-{entry['repeat']}",
                                revision_sha=sha,
                                adapter=adapter,
                                contained_attempt_voids=True,
                            )
                            _append(
                                output,
                                {
                                    **entry,
                                    "result": result.outcome.value,
                                    "code": result.exit_code,
                                    "node": result.test_node,
                                    "exception": result.failure_message[:60],
                                    "fresh": result.fresh_state,
                                    "network_blocked": result.network_blocked,
                                },
                            )
    checks = []
    for entry, observed in zip(expected, _read_jsonl(output), strict=True):
        if any(observed.get(k) != v for k, v in entry.items()):
            raise ValueError("different revision, test, image or repeat")
        failure = entry["role"] == "parent"
        consistent = (
            observed["fresh"]
            and observed["network_blocked"]
            and observed["node"] == "test_repro.py::test_attest_replay"
            and observed["code"] == int(failure)
            and observed["result"] == ("reproduced" if failure else "not_reproduced")
        )
        checks.append(
            {**entry, "consistent": consistent, "exception": observed["exception"].split(":", 1)[0]}
        )
    return checks


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    print(json.dumps(check(args.digest, args.execute), sort_keys=True, indent=2))
