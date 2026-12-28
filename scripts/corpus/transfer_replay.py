"""Controller for running the original D-294 program on projected development pairs."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BOX = ROOT / ".attest/transfer-inputs"
WORK = ROOT / ".attest/corpora/recovered-transfer"
SNAPSHOT = "2155a4bcede822efbf7cd5e2613e4f95c15b97cb3e4383b13b77dfb29cff4527"
PLAN = WORK / "plan.json"
REGISTERED = "cd94249ffc578ffbb6303fb1605107f4cdb01eeff327bf0685936650e1a389b9"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_source(box):
    table = BOX / "snapshot.json"
    if digest(table) != SNAPSHOT:
        raise ValueError("unknown D-294 program")
    expected = json.loads(table.read_bytes())
    for name, value in expected.items():
        path = box / name
        if path.resolve() != path or digest(path) != value:
            raise ValueError("source digest changed")
    for path in [box / "src", box / "scripts/corpus"]:
        if any(p.is_file() and str(p.relative_to(box)) not in expected for p in path.rglob("*")):
            raise ValueError("unexpected code in snapshot")


def confirmed():
    import recovery_trials as oracle

    jobs = oracle.validated()
    if not oracle.FOLLOW.is_dir() or set(oracle.PHASE.iterdir()) != {
        oracle.PHASE / j["head"] for j in jobs
    }:
        raise ValueError("discovery incomplete")
    keep = []
    for job in jobs:
        row, _ = oracle.discover(job, False)
        if row["reason"] == "boundary":
            keep.append((job, row))
    if set(oracle.FOLLOW.iterdir()) != {oracle.FOLLOW / j["head"] for j, r in keep}:
        raise ValueError("followup incomplete")
    verified = [(j, r) for j, r in keep if oracle.confirm(j, r, False)]
    return verified


def population():
    pairs = sorted({(j["lib"], r["base"], r["head"]) for j, r in confirmed()})
    if len(pairs) != len({p[2] for p in pairs}):
        raise ValueError("conflicting pairs")
    return [dict(library=k, base=b, head=h) for k, b, h in pairs]


def repository(case, work):
    return work / ".attest/corpora/real-forward-20261227" / case["library"] / "repo"


def run_worker(work, case, phase, d=""):
    from transfer_repository import only_pair

    check_source(work)
    only_pair(repository(case, work), case["base"], case["head"])
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(str(work / p) for p in ("src", "scripts/corpus")),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    proc = subprocess.run(
        [
            sys.executable,
            "-P",
            "-W",
            "ignore",
            str(Path(__file__).resolve()),
            "--worker",
            phase,
            "--digest",
            d,
        ],
        env=env,
        cwd=work,
        input=json.dumps(case).encode(),
        check=True,
        capture_output=True,
    )
    return json.loads(proc.stdout)


def collect():
    import recovery_inputs as src
    from transfer_repository import project

    check_source(BOX / "frozen")
    rows = population()
    WORK.mkdir(exist_ok=False)
    outputs = []
    for i, row in enumerate(rows):
        work = WORK / str(i)
        shutil.copytree(BOX / "frozen", work)
        project(src.HOME / row["library"], repository(row, work), row["base"], row["head"])
        record = run_worker(work, row, "plan")
        if record["pair"] != row or len(record["jobs"]) > 9:
            raise ValueError("unregistered input")
        outputs.append(record)
        print(i, len(record["jobs"]), flush=True)
    with PLAN.open("x") as f:
        json.dump(outputs, f, sort_keys=True)
    print(digest(PLAN), len(rows), sum(len(r["jobs"]) for r in outputs))


def one(phase, plan_digest):
    # Imported only inside the historical process. Never import the scoring controller.
    import joint_policy as j
    from client_score import check_bundle_inventory, index_trials, verify_trial

    if Path.cwd() != j.client.ROOT:
        raise ValueError("not running the pinned historical program")
    case = json.loads(sys.stdin.buffer.read())
    p = j.client.Pair(**case)
    if phase == "plan":
        try:
            content = j.build(p, j.CORPUS)
        except (
            ValueError,
            RuntimeError,
            OSError,
            SyntaxError,
            RecursionError,
            subprocess.SubprocessError,
        ) as exc:
            content = dict(
                pair=case,
                jobs=[],
                runtime={"status": "plan_unavailable"},
                reason=type(exc).__name__,
            )
        with Path("requests.json").open("x") as f:
            json.dump(content, f, sort_keys=True)
        print(json.dumps(content, sort_keys=True))
        return
    record = json.loads(Path("requests.json").read_bytes())
    dest = Path.cwd() / "results"
    repo = j.CORPUS / p.library / "repo"
    if phase == "run":
        dest.mkdir(exist_ok=False)
    image = record["runtime"].get("image")
    if image:
        pinned = j.client.ContainerImage(image, image)
        backend = j.client.BackendSelection(
            j.client.ContainerAdapter(pinned), j.client.CONTAINER_PROFILE, "joint", pinned
        )
    if phase not in ("run", "audit") or record["pair"] != case:
        raise ValueError("unknown trial")
    outcomes = []
    for job in record["jobs"]:
        root = dest / job["unit"]
        if job["diff"] != j._digest(p.diff(repo=repo)) or job["pair"] != case:
            raise ValueError("trial mismatch")
        path = root / "trials.jsonl"
        if phase == "run":
            (root / p.library).mkdir(parents=True)
            if image:
                t = j.client.execute(root, plan_digest, job, 0, backend, repo)
            else:
                t = dict(
                    index=0,
                    unit=job["unit"],
                    plan=plan_digest,
                    certification="backend_unavailable",
                    receipt="",
                    bundle="",
                )
            j._append(path, t)
        data = j._read_jsonl(path)
        index_trials([job], data, plan_digest)
        check_bundle_inventory(root, data)
        (t,) = data
        if t.get("image") != image or bool(image) == (t["certification"] == "backend_unavailable"):
            raise ValueError("unexpected environment")
        classified = False
        if t["certification"] == "accepted":
            classified = verify_trial(root, p, job, t, job["change"])
        outcomes.append(
            dict(
                status=j.reason(t),
                classified=classified,
                source=job["calls"][0]["sources"][0],
                sealed=t["receipt"],
                base=t.get("base", []),
                head=t.get("head", []),
                elapsed=t.get("seconds"),
            )
        )
    if set(dest.iterdir()) != {dest / x["unit"] for x in record["jobs"]}:
        raise ValueError("missing results")
    print(json.dumps(outcomes))


def process(phase):
    if digest(PLAN) != REGISTERED:
        raise ValueError("unknown execution plan")
    records = json.loads(PLAN.read_bytes())
    rows = population()
    if [r["pair"] for r in records] != rows:
        raise ValueError("sample changed")
    results = []
    for i, (case, record) in enumerate(zip(rows, records, strict=True)):
        work = WORK / str(i)
        if json.loads((work / "requests.json").read_bytes()) != record:
            raise ValueError("changed requests")
        out = run_worker(work, case, phase, REGISTERED)
        results.append(
            dict(
                key=hashlib.sha256(case["head"].encode()).hexdigest(),
                runtime=record["runtime"],
                results=out,
            )
        )
    print(
        json.dumps(
            dict(
                plan=REGISTERED,
                program=SNAPSHOT,
                changes=len(rows),
                counts=Counter(t["status"] for r in results for t in r["results"]),
                entries=results,
                precision=None,
                major_recall=None,
            ),
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--worker", choices=["plan", "run", "audit"])
    args.add_argument("--digest")
    args.add_argument("--controller", choices=["freeze", "run", "audit"])
    opt = args.parse_args()
    if opt.worker:
        one(opt.worker, opt.digest)
    elif opt.controller == "freeze":
        collect()
    elif opt.controller:
        process(opt.controller)
    else:
        args.error("controller action required")
