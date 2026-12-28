"""Case inventory only. No detector inputs or aggregate performance estimates."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import re
import subprocess
import tarfile
from collections import Counter, defaultdict, deque

import history_extension as remainder
import history_inputs as src
import history_oracles as pilot
import source_controls as controls

BASELINE = "5ecbdb769ae78cff0a86fb44bde72c6de65fb8b4"
CONTROL = "5f16b7d818c65f69809a5f364e02b310165ad3020858d2a8c85503194a089f0a"
OUT = src.BASE / "paired-ledger.json"
PREVIOUS = "b8bfd80a820a6109aeae3c226c60c01b4dcef562f3f33f620600d07b3bcbb2b1"


def digest(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def exposure():
    previous = set()
    pattern = re.compile(rb"(?<![0-9a-fA-F])[0-9a-fA-F]{40}(?![0-9a-fA-F])")

    def include(raw):
        previous.update(s.decode("ascii").lower() for s in pattern.findall(raw))

    archive = subprocess.check_output(
        ["git", "archive", BASELINE, "docs/acceptance", "benchmarks"], cwd=src.ROOT
    )
    with tarfile.open(fileobj=io.BytesIO(archive)) as files:
        for member in files:
            if member.isfile():
                include(files.extractfile(member).read())
    root = src.BASE.parent
    for glob, count in [
        ("forward-window/*.json*", 4),
        ("history-recovery/*.json*", 4),
        ("real-forward-20261227/other/*/scan.jsonl", 8),
        ("real-forward-20261227/oracles-project/truth.json", 1),
        ("real-forward-20261227/joint-policy/plan.jsonl", 1),
    ]:
        paths = list(root.glob(glob))
        if len(paths) != count:
            raise ValueError("missing previous exposure data")
        for p in paths:
            if p.resolve() != p or not p.is_file():
                raise ValueError("indirect previous data")
            include(p.read_bytes())
    return previous, digest("\n".join(sorted(previous)))


def endpoints(row):
    return {row["head"], row["base"]}


def versions(row):
    return endpoints(row) | {row["parent"], row["fix"]}


def pair(boundaries, candidates, previous, fixes, repairs):
    seen = set()
    kept = set()
    forbidden = previous | repairs
    rows = sorted(
        boundaries,
        key=lambda r: (r["lib"], digest("intro|" + r["head"] + "|" + r["fix"])),
    )
    choices = []
    for record in rows:
        all_versions = versions(record)
        forbidden.update(all_versions)
        if previous & all_versions:
            reason = "previous"
        elif record["head"] in fixes:
            reason = "also_repair"
        elif record["head"] in seen:
            reason = "duplicate"
        elif kept & all_versions:
            reason = "shared_version"
        else:
            reason = "available"
            kept.update(all_versions)
        if reason not in {"previous", "also_repair"}:
            seen.add(record["head"])
        choices.append(dict(**record, state=reason))
    queue = defaultdict(deque)
    listings = []
    occupied = set()
    for c in candidates:
        if occupied & endpoints(c):
            raise ValueError("controls not disjoint")
        occupied.update(endpoints(c))
        if endpoints(c) & previous:
            reason = "previous"
        elif endpoints(c) & forbidden:
            reason = "overlap"
        else:
            reason = "unused"
        row = dict(lib=c["lib"], base=c["base"], head=c["head"], state=reason)
        listings.append(row)
        if reason == "unused":
            queue[c["lib"]].append(row)
    for record in choices:
        if record["state"] == "available":
            local = queue[record["lib"]]
            if local:
                control = local.popleft()
                control.update(state="paired")
                record.update(state="paired", control=control["head"])
            else:
                record.update(state="without_control")
    return dict(boundaries=choices, controls=listings)


def gather():
    previous, checksum = exposure()
    if checksum != PREVIOUS or src.digest(controls.OUT) != CONTROL:
        raise ValueError("changed earlier exposure or control ledger")
    with contextlib.redirect_stdout(io.StringIO()):
        controls.audit(False)
        pilot.audit("audit")
        remainder.audit()
    candidates = list(
        controls.retain(r for r in src.read(controls.OUT) if r["state"] == "candidate")
    )
    if len(candidates) != 353:
        raise ValueError("unexpected controls")
    fixes = set()
    repairs = set()
    boundaries = []
    for name, group in (("pilot", pilot), ("remainder", remainder)):
        jobs, history = group.read_plan()
        for job in jobs:
            fixes.add(job["head"])
            repairs.update(endpoints(job))
            row, _ = group.explore(job, history, False)
            if row["reason"] == "boundary" and group.repeat(job, row, False):
                boundaries.append(
                    dict(
                        lib=job["lib"],
                        origin=name,
                        base=row["base"],
                        head=row["head"],
                        parent=job["base"],
                        fix=job["head"],
                    )
                )
    if len(fixes) != 2389:
        raise ValueError("missing repair census")
    return pair(boundaries, candidates, previous, fixes, repairs)


def main(action):
    if action == "exposure":
        earlier, key = exposure()
        print(len(earlier), key)
        return
    data = gather()
    if action == "run":
        pilot.write(OUT, data)
    if data != pilot.load(OUT):
        raise ValueError("ledger changed")
    chosen = [r for r in data["boundaries"] if r["state"] == "paired"]
    by_repo = Counter(r["lib"] for r in chosen)
    print(
        json.dumps(
            dict(
                earlier=PREVIOUS,
                inventory=src.INVENTORY,
                ledger=src.digest(OUT),
                pilot=pilot.REGISTERED,
                remainder=remainder.REGISTERED,
                controls=CONTROL,
                introductions={
                    source: Counter(r["state"] for r in data["boundaries"] if r["origin"] == source)
                    for source in ("pilot", "remainder")
                },
                control_states=Counter(r["state"] for r in data["controls"]),
                pairs=len(chosen),
                projects=len(by_repo),
                project_sizes=sorted(by_repo.values(), reverse=True),
                adjudicated=0,
                major_recall=None,
                precision=None,
            ),
            sort_keys=True,
            indent=2,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("exposure", "run", "audit"))
    main(parser.parse_args().action)
