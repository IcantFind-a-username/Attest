"""Post-run audit. Do not expose any repair objects to discovery or certification."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def validate(rows, choices):
    if len(rows) != 6 or len(choices) != 6:
        raise ValueError("expected a complete pair of triplicates")
    matched = True
    for actual, key in zip(rows, choices, strict=True):
        if any(actual[k] != v for k, v in key.items()):
            raise ValueError("different study or observation")
        before = key["side"] == "parent"
        matched &= bool(
            actual["fresh"] is True
            and actual["network_blocked"] is True
            and type(actual["code"]) is int
            and actual["code"] == int(before)
            and actual["node"] == "test_repro.py::test_attest_replay"
            and actual["outcome"] == ("reproduced" if before else "not_reproduced")
            and (
                not before
                or (key["exception_class"] and actual["exception"] == key["exception_class"])
            )
        )
    return matched


def trials(*, execute):
    # Run inside the original D-294 checkout in a separate scoring process.
    from client_score import verify_trial
    from joint_repairs import (
        Observation,
        ProbeSpec,
        _append,
        _digest,
        _git,
        _read_jsonl,
        client,
        replay,
        replay_test_body,
    )

    inputs = json.load(sys.stdin)
    if Path.cwd() != client.ROOT:
        raise ValueError("unexpected checkout")
    folder = Path(inputs["work"])
    output = folder / "repairs.jsonl"
    if execute:
        output.touch(exist_ok=False)
    expected = []
    seen = set()
    for i, record in enumerate(inputs["plan"]):
        pair = client.Pair(**record["pair"])
        repo = Path(inputs["repos"]) / pair.library
        labels = inputs["labels"][pair.head]
        if not labels or any(lab["pair"] != record["pair"] for lab in labels):
            raise ValueError("mismatched pair")
        for job in record["jobs"]:
            root = folder / str(i) / "results" / job["unit"]
            (t,) = _read_jsonl(root / "trials.jsonl")
            if t["certification"] != "accepted":
                continue
            if t["receipt"] in seen or t["plan"] != inputs["digest"]:
                raise ValueError("duplicate or foreign receipt")
            seen.add(t["receipt"])
            site = job["change"]
            classified = verify_trial(root, pair, job, t, site)
            obs = t["observation"]
            test = replay_test_body(
                ProbeSpec(**job["calls"][0]["spec"]), Observation(obs["kind"], obs["detail"])
            )
            candidate = client.StoredCandidate(
                "joint-repair-" + pair.head[:12],
                client.Finding("Prior client call", site["path"], site["line"], "", ""),
                0.0,
                "shadow",
                0.0,
            )
            for label in labels:
                if _git(repo, "rev-parse", label["fix"] + "^").strip() != label["parent"]:
                    raise ValueError("not an adjacent repair")
                for side in ("parent", "fix"):
                    revision = label[side]
                    keys = [
                        dict(
                            case=_digest(pair.head),
                            repair=_digest(label["fix"]),
                            side=side,
                            revision=_digest(revision),
                            receipt=t["receipt"],
                            image=t["image"],
                            test=_digest(test),
                            classified=classified,
                            exception_class=obs["head_detail"]
                            if obs["head_kind"] == "exception"
                            else None,
                            repeat=n,
                        )
                        for n in range(3)
                    ]
                    expected.extend(keys)
                    if execute:
                        runs = replay(repo, revision, side, candidate, t["image"], test)
                        for key, run in zip(keys, runs, strict=True):
                            _append(output, {**key, **run})
    rows = _read_jsonl(output)
    if len(rows) != len(expected):
        raise ValueError("incomplete inventory")
    matched = []
    for start in range(0, len(rows), 6):
        key = expected[start]
        if validate(rows[start : start + 6], expected[start : start + 6]) and key["classified"]:
            matched.append({k: key[k] for k in ("case", "repair", "receipt")})
    print(
        json.dumps(
            dict(
                digest=inputs["digest"],
                introductions=len(inputs["plan"]),
                seals=len(seen),
                observations=rows,
                replay_matches=matched,
                distinct_replayed=len({m["case"] for m in matched}),
                major_recall=None,
                precision=None,
            ),
            indent=2,
            sort_keys=True,
        )
    )


def evaluate(action):
    from collections import defaultdict

    import transfer_replay as t
    from recovery_inputs import HOME

    program = Path(t.__file__)
    original = (t.BOX / "report.json").read_bytes()
    audit = subprocess.check_output(
        [sys.executable, "-W", "ignore", program, "--controller", "audit"]
    )
    if original != audit:
        raise ValueError("different detection results")
    labels = defaultdict(list)
    for job, row in t.confirmed():
        pair = dict(library=job["lib"], base=row["base"], head=row["head"])
        labels[row["head"]].append(dict(pair=pair, parent=job["base"], fix=job["head"]))
    work = t.BOX / "frozen"
    t.check_source(work)
    content = dict(
        work=str(t.WORK),
        digest=t.REGISTERED,
        plan=json.loads(t.PLAN.read_bytes()),
        labels=labels,
        repos=str(HOME),
    )
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(str(work / p) for p in ("src", "scripts/corpus")),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    subprocess.run(
        [sys.executable, "-P", "-W", "ignore", Path(__file__).resolve(), action, "--worker"],
        cwd=work,
        env=env,
        input=json.dumps(content).encode(),
        check=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "audit"))
    parser.add_argument("--worker", action="store_true")
    option = parser.parse_args()
    if option.worker:
        trials(execute=option.action == "run")
    else:
        evaluate(option.action)
