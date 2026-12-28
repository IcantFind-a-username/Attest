"""Score-only follow-up for the sealed D-294 development introductions."""

from __future__ import annotations

import argparse
import json
import re

import joint_policy as plan
from container_pairing import _append, _digest, _git, _read_jsonl
from joint_policy import CORPUS, FROZEN_PLAN, ROOT, TRIALS, client

from attest.review.executor import execute_repro
from attest.review.probe import Observation, ProbeSpec, replay_test_body
from attest.review.relation_shadow import _revision

CONFIRM = ROOT / "repairs.jsonl"


def validate(labels, pair):
    relevant = [x for x in labels if x["head"] == pair.head]
    if not relevant or any(
        x["base"] != pair.base or x["library"] != pair.library for x in relevant
    ):
        raise ValueError("unregistered boundary")
    return relevant


def replay(repo, revision, side, candidate, image, test):
    adapter = client.ContainerAdapter(client.ContainerImage(image, image))
    with _revision(repo, revision) as tree:
        for i in range(3):
            result = execute_repro(
                repo,
                candidate,
                client.ReproSpec(test),
                client.LIMITS,
                tree=tree,
                run_label=side + str(i),
                revision_sha=revision,
                adapter=adapter,
                contained_attempt_voids=True,
            )
            name = result.failure_message.split(":", 1)[0]
            yield dict(
                outcome=result.outcome.value,
                node=result.test_node,
                code=result.exit_code,
                network_blocked=result.network_blocked,
                fresh=result.fresh_state,
                exception=name if re.fullmatch(r"[A-Za-z_][a-zA-Z_0-9]*", name) else "",
            )


def check(execute):
    report = plan.audit(FROZEN_PLAN)
    groups = plan.cohort()
    labels = json.loads((CORPUS / "oracles-project/truth.json").read_text())["cases"]
    if execute and CONFIRM.exists():
        raise ValueError("existing repair results")
    expected = []
    for pair, row in zip(groups, plan.read(FROZEN_PLAN), strict=True):
        if groups[pair] != "boundary":
            continue
        matches = validate(labels, pair)
        for job in row["jobs"]:
            root = TRIALS / job["unit"]
            (trial,) = _read_jsonl(root / "trials.jsonl")
            if trial["certification"] != "accepted":
                continue
            obs = trial["observation"]
            image = trial["image"]
            test = replay_test_body(
                ProbeSpec(**job["calls"][0]["spec"]), Observation(obs["kind"], obs["detail"])
            )
            if (
                obs["recordings"] != 3
                or (root / trial["bundle"] / "test_repro.py").read_text()
                != test.rstrip("\n") + "\n"
            ):
                raise ValueError("changed test")
            change = job["change"]
            candidate = client.StoredCandidate(
                "joint-repair-" + pair.head[:12],
                client.Finding("Prior client call", change["path"], change["line"], "", ""),
                0.0,
                "shadow",
                0.0,
            )
            repo = CORPUS / pair.library / "repo"
            for label in matches:
                if _git(repo, "rev-parse", label["fix"] + "^").strip() != label["parent"]:
                    raise ValueError("wrong repair parent")
                for side in ("parent", "fix"):
                    sha = label[side]
                    keys = [
                        dict(
                            head=pair.head,
                            fix=label["fix"],
                            receipt=trial["receipt"],
                            image=image,
                            test=_digest(test),
                            revision=sha,
                            side=side,
                            repeat=i,
                            head_exception=obs["head_detail"]
                            if obs["head_kind"] == "exception"
                            else None,
                        )
                        for i in range(3)
                    ]
                    expected.extend(keys)
                    if execute:
                        runs = replay(repo, sha, side, candidate, image, test)
                        for key, run in zip(keys, runs, strict=True):
                            _append(CONFIRM, {**key, **run})
    observations = _read_jsonl(CONFIRM) if CONFIRM.exists() else []
    results = {}
    for actual, key in zip(observations, expected, strict=True):
        if any(actual[k] != v for k, v in key.items()):
            raise ValueError("replay inventory mismatch")
        failed = key["side"] == "parent"
        valid = (
            actual["fresh"] is True
            and actual["network_blocked"] is True
            and actual["code"] == int(failed)
            and actual["node"] == "test_repro.py::test_attest_replay"
            and actual["outcome"] == ("reproduced" if failed else "not_reproduced")
            and (
                not failed
                or (key["head_exception"] and actual["exception"] == key["head_exception"])
            )
        )
        target = (key["head"], key["fix"], key["receipt"])
        results.setdefault(target, []).append(bool(valid))
    matches = [
        dict(head=head, fix=fix, receipt=seal)
        for (head, fix, seal), verdicts in results.items()
        if len(verdicts) == 6 and all(verdicts)
    ]
    baseline = client.ROOT / "docs/acceptance/evidence/2026-12-28-usage-traces/report.json"
    before = json.loads(baseline.read_text())["edges"]
    if {e["head"] for e in before if e["role"] == "boundary"} != {
        p.head for p in groups if groups[p] == "boundary"
    }:
        raise ValueError("different baseline population")
    old = {
        e["head"]
        for e in before
        if e["role"] == "boundary" and any(t.get("sealed") for t in e["trials"])
    }
    confirmed = {m["head"] for m in matches}
    return dict(
        plan=FROZEN_PLAN,
        boundaries=report["totals"]["boundary"]["edges"],
        replay_matches=matches,
        gained=sorted(confirmed - old),
        kept=sorted(confirmed & old),
        lost=sorted(old - confirmed),
        observations=observations,
        major_recall=None,
        precision=None,
    )


if __name__ == "__main__":
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument("action", choices=("run", "audit"))
    options = command.parse_args()
    print(json.dumps(check(options.action == "run"), indent=2, sort_keys=True))
