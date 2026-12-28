"""After D-306. Confirm causal behavior of an abstention without counting or publishing it."""

from __future__ import annotations

import argparse
import json

import recovery_inputs
import sequence_audit as s
from container_pairing import _append, _digest, _git, _read_jsonl
from joint_repairs import Observation, ProbeSpec, client, replay, replay_test_body
from transfer_repairs import validate

HOME = s.j.CORPUS / "sequence-repair-check"
OUT = HOME / "runs.jsonl"


def check(execute):
    pairs, _, recovered, plan = s.registered()
    targets = []
    for index, (pair, row) in enumerate(zip(pairs, plan, strict=True)):
        if not row["jobs"]:
            continue
        work = s.HOME / str(index)
        inspected = s.t.run_worker(work, row["pair"], "audit", s.FROZEN)
        for job, report in zip(row["jobs"], inspected, strict=True):
            if pair not in recovered or report["status"] != "intent_unknown" or report["sealed"]:
                raise ValueError("different experimental outcome")
            path = work / "results" / job["unit"] / "trials.jsonl"
            (t,) = _read_jsonl(path)
            obs = t["observation"]
            if (
                obs["recordings"] != 3
                or obs["head_kind"] != "exception"
                or t["base"] != ["not_reproduced"] * 3
                or t["head"] != ["reproduced"] * 3
            ):
                raise ValueError("missing original comparison")
            test = replay_test_body(
                ProbeSpec(**job["calls"][0]["spec"]), Observation(obs["kind"], obs["detail"])
            )
            site = job["change"]
            candidate = client.StoredCandidate(
                "sequence-diagnostic-" + pair.head[:12],
                client.Finding("Sequence observation", site["path"], site["line"], "", ""),
                0.0,
                "shadow",
                0.0,
            )
            labels = [
                j
                for j, r in s.t.confirmed()
                if (j["lib"], r["base"], r["head"]) == (pair.library, pair.base, pair.head)
            ]
            if not labels:
                raise ValueError("missing repair")
            for label in labels:
                repo = recovery_inputs.HOME / pair.library
                if _git(repo, "rev-parse", label["head"] + "^").strip() != label["base"]:
                    raise ValueError("different repair parent")
                for side, sha in (("parent", label["base"]), ("fix", label["head"])):
                    keys = [
                        dict(
                            case=_digest(pair.head),
                            side=side,
                            revision=_digest(sha),
                            trial=s.t.digest(path),
                            image=t["image"],
                            test=_digest(test),
                            exception_class=obs["head_detail"],
                            repeat=n,
                        )
                        for n in range(3)
                    ]
                    targets.append((keys, repo, sha, side, candidate, t["image"], test))
    if len(targets) != 2:
        raise ValueError("unexpected population")
    if execute:
        HOME.mkdir(exist_ok=False)
        for keys, *args in targets:
            for key, run in zip(keys, replay(*args), strict=True):
                _append(OUT, {**key, **run})
    rows = _read_jsonl(OUT)
    matched = validate(rows, [key for keys, *_ in targets for key in keys])
    return dict(
        confirmed_behavior_only=matched,
        certified=False,
        published=False,
        original_plan=s.FROZEN,
        observations=rows,
        precision=None,
        major_recall=None,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["run", "audit"])
    print(json.dumps(check(parser.parse_args().action == "run"), indent=2, sort_keys=True))
