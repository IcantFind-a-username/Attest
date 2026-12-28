"""D-293 offline pilot. No default review or automatic image selection changes."""

from __future__ import annotations

import json
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from callback_clients import ClientPair, decorators, new_gaps
from client_score import check_bundle_inventory, index_trials, verify_trial
from container_pairing import _append, _digest, _read_jsonl
from usage_audit import CORPUS, client, location, population

from attest.review.diffs import parse_diff
from attest.review.executor import execute_repro
from attest.review.probe import Observation, ProbeSpec, probe_test_body, replay_test_body
from attest.review.relation_shadow import (
    MAX_FILES,
    MAX_SOURCE,
    Unobserved,
    _Experiment,
    _git,
    _revision,
)
from attest.review.relations import _body, _module

HOME = CORPUS / "callback-clients"
DIGEST = "e2e951c03aa748bf3b55ca9122a14a926dedc14cc940327359aab78cda79fd04"
if not __debug__:
    raise RuntimeError("this study requires enabled checks")


def new_pairs(repo, p):
    text = _git(
        repo,
        "diff",
        "--no-color",
        "--no-ext-diff",
        "--no-renames",
        "--no-textconv",
        "-U0",
        p.base,
        p.head,
        "--",
        "*.py",
    ).decode("utf-8", "replace")
    diff = parse_diff(text)
    paths = sorted(diff.added_lines.keys() - diff.new_files)
    for path in paths[:MAX_FILES]:
        if not _module(path):
            continue
        txt = [_git(repo, "cat-file", "blob", sha + ":" + path) for sha in (p.base, p.head)]
        if any(len(t) > MAX_SOURCE for t in txt):
            continue
        old, new = (s.decode("utf-8", "replace") for s in txt)
        try:
            matches = list(new_gaps(path, old, new, diff.added_lines[path]))
        except (ValueError, RecursionError, SyntaxError):
            continue
        for root, key, previous, current, changed in matches:
            with _revision(repo, p.base) as tree:
                for inputs in decorators(tree, root, key):
                    yield ClientPair(
                        path,
                        root,
                        current.name,
                        "iterator",
                        "base_client",
                        ("", ""),
                        _body(previous),
                        _body(current),
                        changed,
                        inputs,
                    )


def build(p, repo):
    extras = Path(".attest/runtime-extra/abi/plan.jsonl")
    assert (
        _digest(extras.read_text())
        == "e0cba5615ebf468acf9c1d10e20479e080a5dbe9b3b2745f671c04f1ec1648ba"
    )
    images = {r["sha"]: r["extended"] for r in _read_jsonl(extras)}
    status = "planned"
    pair = None
    job = None
    try:
        it = new_pairs(repo, p)
        try:
            pair = next(it, None)
        finally:
            it.close()
    except Unobserved as exc:
        status = str(exc)
    if pair:
        job = dict(
            pair=asdict(p),
            unit="cb-" + p.head,
            diff=_digest(p.diff(repo=repo)),
            calls=[asdict(client.Call(pair.probe(1), "default", ("base_callback",)))],
            change=asdict(client.Change(pair.path, pair.changed[0], (pair.symbol,))),
            digests=[_digest(probe_test_body(pair.probe(k))) for k in (0, 1)],
            image=images.get(p.base),
        )
    return dict(pair=asdict(p), status=status, job=job), pair


def freeze():
    HOME.mkdir()
    for p, g in population().items():
        row, pair = build(p, location(g) / p.library / "repo")
        _append(HOME / "plan.jsonl", row)
        if pair:
            print(p.library, p.head[:8], pair.symbol, flush=True)
    print(_digest((HOME / "plan.jsonl").read_text()))


def run(digest, execute):
    path = HOME / "plan.jsonl"
    assert _digest(path.read_text()) == digest == DIGEST
    groups = population()
    results = []
    roots = set()
    output = HOME / "trials"
    if execute:
        output.mkdir()
    for row, (p, g) in zip(_read_jsonl(path), groups.items(), strict=True):
        assert row["pair"] == asdict(p)
        repo = location(g) / p.library / "repo"
        job = row["job"]
        if not job:
            continue
        root = output / job["unit"]
        roots.add(root)
        if execute:
            current, pair = build(p, repo)
            assert json.loads(json.dumps(current)) == row
            (root / p.library).mkdir(parents=True)
            with _revision(repo, p.base) as old, _revision(repo, p.head) as new:
                if job["image"]:
                    rows = _read_jsonl(Path(".attest/runtime-extra/abi/plan.jsonl"))
                    parent = next(
                        r["original"]
                        for r in rows
                        if r["sha"] == p.base and r["extended"] == job["image"]
                    )
                    assert (
                        client.image_id("attest-extra-test-" + parent[7:23] + ":3") == job["image"]
                    )
                    image = client.ContainerImage(job["image"], job["image"])
                    backend = client.BackendSelection(
                        client.ContainerAdapter(image),
                        client.CONTAINER_PROFILE,
                        "supplemental",
                        image,
                    )
                else:
                    backend = client.select_backend(old, production=True, remaining_s=240)
                if backend.adapter is not None:
                    experiment = _Experiment(
                        repo,
                        "priv-" + job["unit"],
                        backend.adapter,
                        client.LIMITS,
                        time.monotonic() + 600,
                        time.monotonic,
                    )
                    obs = experiment.measure(pair, ((p.base, old), (p.head, new)))
                    _append(root / "signals.jsonl", obs)
                    t = client.execute(root, digest, job, 0, backend, repo)
                else:
                    _append(
                        root / "signals.jsonl",
                        dict(outcome="deferred", reason="backend_unavailable", runs=0),
                    )
                    t = dict(
                        unit=job["unit"],
                        index=0,
                        certification="backend_unavailable",
                        bundle="",
                        receipt="",
                        plan=digest,
                    )
                _append(root / "trials.jsonl", t)
        (obs,) = _read_jsonl(root / "signals.jsonl")
        if obs.get("reason") != "backend_unavailable":
            assert obs["test_digests"] == job["digests"] and obs["calls"] == []
            if obs["outcome"] != "deferred":
                assert obs["runs"] == 12 and obs["base"] == ["value", "value"]
                assert any(obs["executed_change"])
        trials = _read_jsonl(root / "trials.jsonl")
        index_trials([job], trials, digest)
        check_bundle_inventory(root, trials)
        t = trials[0]
        if t["certification"] == "accepted":
            verify_trial(root, p, job, t, job["change"])
        results.append(
            dict(
                role=g,
                head=p.head,
                shadow=obs["outcome"],
                reason=obs.get("reason"),
                runs=obs["runs"],
                base=obs.get("base"),
                new=obs.get("head"),
                image=t.get("image"),
                offline=t["certification"],
                sealed=t["receipt"],
            )
        )
    assert roots and set(output.iterdir()) == roots
    return dict(plan=digest, edges=Counter(groups.values()), results=results)


def check(execute):
    details = run(DIGEST, False)
    (match,) = details["results"]
    assert match["role"] == "boundary" and match["offline"] == "accepted"
    (job,) = [p["job"] for p in _read_jsonl(HOME / "plan.jsonl") if p["job"]]
    root = HOME / "trials" / job["unit"]
    (trial,) = _read_jsonl(root / "trials.jsonl")
    obs = trial["observation"]
    assert obs["recordings"] == 3 and obs["detail"] == "1" and obs["head_detail"] == "TypeError"
    test = replay_test_body(
        ProbeSpec(**job["calls"][0]["spec"]), Observation(obs["kind"], obs["detail"])
    )
    assert (root / trial["bundle"] / "test_repro.py").read_text() == test.rstrip("\n") + "\n"
    (label,) = [
        r
        for r in json.loads((CORPUS / "oracles-project/truth.json").read_text())["cases"]
        if r["head"] == match["head"]
    ]
    repo = CORPUS / label["library"] / "repo"
    key = trial["image"]
    adapter = client.ContainerAdapter(client.ContainerImage(key, key))
    path = HOME / "confirmation.jsonl"
    if execute:
        assert not path.exists()
    expected = []
    for side in ["parent", "fix"]:
        sha = label[side]
        expected.extend([(side, sha, i) for i in range(3)])
        if not execute:
            continue
        candidate = client.StoredCandidate(
            "cb-repair-" + match["head"][:12],
            client.Finding(
                "Prior client constructor call",
                job["change"]["path"],
                job["change"]["line"],
                "",
                "",
            ),
            0.0,
            "shadow",
            0.0,
        )
        with _revision(repo, sha) as tree:
            for i in range(3):
                out = execute_repro(
                    repo,
                    candidate,
                    client.ReproSpec(test),
                    client.LIMITS,
                    tree=tree,
                    run_label=side + str(i),
                    revision_sha=sha,
                    adapter=adapter,
                    contained_attempt_voids=True,
                )
                _append(
                    path,
                    dict(
                        side=side,
                        revision=sha,
                        repeat=i,
                        outcome=out.outcome.value,
                        node=out.test_node,
                        code=out.exit_code,
                        network_blocked=out.network_blocked,
                        fresh=out.fresh_state,
                        image=key,
                        body=_digest(test),
                        exception=out.failure_message.split(":", 1)[0][:50],
                    ),
                )
    data = _read_jsonl(path)
    for record, exp in zip(data, expected, strict=True):
        assert (
            (record["side"], record["revision"], record["repeat"]) == exp
            and record["image"] == key
            and record["body"] == _digest(test)
        )
        fail = exp[0] == "parent"
        record["matches"] = (
            record["code"] == int(fail)
            and record["outcome"] == ("reproduced" if fail else "not_reproduced")
            and record["fresh"]
            and record["network_blocked"]
            and record["node"] == "test_repro.py::test_attest_replay"
        )
    return {**details, "repair": data}


if __name__ == "__main__":
    import argparse

    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument("action", choices=("freeze", "run", "audit", "repair", "check"))
    option = command.parse_args()
    if option.action == "freeze":
        freeze()
    elif option.action in ("run", "audit"):
        print(json.dumps(run(DIGEST, option.action == "run"), indent=2))
    else:
        print(json.dumps(check(option.action == "repair"), indent=2))
