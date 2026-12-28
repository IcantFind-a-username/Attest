"""Recheck every development seal in the combined study, then map repair tests."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

# Run as a standalone program in the original environment. Only import the scoring
# layer after the detector's complete and independent audit matches the ledger.


def grade(execute):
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
    from transfer_repairs import validate

    source = json.load(sys.stdin)
    dest = Path(source["rows"])
    if execute:
        dest.touch(exist_ok=False)
    expected = []
    seals = []
    for target in source["checks"]:
        job = target["job"]
        folder = Path(target["folder"])
        (trial,) = _read_jsonl(folder / "trials.jsonl")
        pair = client.Pair(**job["pair"])
        site = job["change"]
        classified = verify_trial(folder, pair, job, trial, site)
        receipt = trial["receipt"]
        if not receipt or receipt in seals or trial["plan"] != source["plan"]:
            raise ValueError("unexpected or repeated receipt")
        seals.append(receipt)
        if not target["repairs"]:
            continue
        obs = trial["observation"]
        image = trial["image"]
        test = replay_test_body(
            ProbeSpec(**job["calls"][0]["spec"]), Observation(obs["kind"], obs["detail"])
        )
        candidate = client.StoredCandidate(
            "combined-check-" + pair.head[:12],
            client.Finding("Prior client call", site["path"], site["line"], "", ""),
            0.0,
            "shadow",
            0.0,
        )
        for label in target["repairs"]:
            repo = Path(label["repo"])
            if (label["base"], label["head"], label["library"]) != (
                pair.base,
                pair.head,
                pair.library,
            ):
                raise ValueError("wrong introduction")
            if _git(repo, "rev-parse", label["fix"] + "^").strip() != label["parent"]:
                raise ValueError("wrong repair parent")
            for side in ("parent", "fix"):
                revision = label[side]
                keys = [
                    dict(
                        case=_digest(pair.head),
                        repair=_digest(label["fix"]),
                        side=side,
                        revision=_digest(revision),
                        receipt=receipt,
                        image=image,
                        test=_digest(test),
                        classified=classified,
                        repeat=n,
                        exception_class=obs["head_detail"]
                        if obs["head_kind"] == "exception"
                        else None,
                    )
                    for n in range(3)
                ]
                expected.extend(keys)
                if execute:
                    for key, run in zip(
                        keys, replay(repo, revision, side, candidate, image, test), strict=True
                    ):
                        _append(dest, {**key, **run})
    data = _read_jsonl(dest)
    if len(data) != len(expected):
        raise ValueError("missing or extra result")
    matches = []
    for k in range(0, len(expected), 6):
        if validate(data[k : k + 6], expected[k : k + 6]) and expected[k]["classified"]:
            matches.append({key: expected[k][key] for key in ("case", "repair", "receipt")})
    print(
        json.dumps(
            dict(
                plan=source["plan"],
                receipts=seals,
                runs=data,
                reproduced=matches,
                different_introductions=len({r["case"] for r in matches}),
                precision=None,
                major_recall=None,
            ),
            sort_keys=True,
            indent=2,
        )
    )


def main(action):
    from collections import defaultdict

    import development_policy as d
    import recovery_inputs as recovered

    folder = d.t.BOX.parent / "development-policy"
    if (folder / "report.json").read_bytes() != subprocess.check_output(
        [sys.executable, "-W", "ignore", Path(d.__file__), "audit"]
    ):
        raise ValueError("detector report changed")
    plan = d.registered()
    pairs, groups, late = d.state.population()
    labels = defaultdict(list)
    for row in d.load(d.j.CORPUS / "oracles-project/truth.json")["cases"]:
        labels[row["head"]].append(dict(**row, repo=str(d.j.CORPUS / row["library"] / "repo")))
    for job, row in d.t.confirmed():
        labels[row["head"]].append(
            dict(
                library=job["lib"],
                base=row["base"],
                head=row["head"],
                parent=job["base"],
                fix=job["head"],
                repo=str(recovered.HOME / job["lib"]),
            )
        )
    if (
        set(labels) != {p.head for p in pairs if p in late or groups.get(p) == "boundary"}
        or len(labels) != 18
    ):
        raise ValueError("incomplete introductions")
    checks = []
    for i, (p, rec) in enumerate(zip(pairs, plan, strict=True)):
        for job in rec["jobs"]:
            root = d.HOME / str(i) / "results" / job["unit"]
            (trial,) = d._read_jsonl(root / "trials.jsonl")
            if trial["certification"] == "accepted":
                checks.append(dict(folder=str(root), job=job, repairs=labels.get(p.head, [])))
    payload = dict(plan=d.REGISTERED, rows=str(folder / "repairs.jsonl"), checks=checks)
    work = d.t.BOX / "frozen"
    d.t.check_source(work)
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(
            [str(work / "src"), str(work / "scripts/corpus"), str(Path(__file__).resolve().parent)]
        ),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    subprocess.run(
        [sys.executable, "-P", "-W", "ignore", Path(__file__).resolve(), action, "--worker"],
        cwd=work,
        input=json.dumps(payload).encode(),
        env=env,
        check=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "audit"))
    parser.add_argument("--worker", action="store_true")
    opt = parser.parse_args()
    if opt.worker:
        grade(opt.action == "run")
    else:
        main(opt.action)
