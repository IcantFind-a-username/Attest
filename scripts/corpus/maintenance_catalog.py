"""Private metadata inventory. Subject text, identities and patches stay inside the controller."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import history_inputs as previous
from history_inputs import check_history, digest, git, read
from history_pairing import PREVIOUS, exposure
from maintenance_nodes import OUTSIDE

HOME = previous.ROOT / ".attest/corpora/maintenance-window"
LEDGER = HOME / "ledger.json"
INVENTORY = HOME / "inventory.jsonl"
HEADS = "de356c216a25f9256428ef0c090ff931a5c218701ba52e3fd0cd24651bcaad8f"
FROZEN = "e7b9eb1e55f5c8af8e3669d57ddfc13fedf88bfcd0cc6c5a0c59ee8a6ddc2891"
FIX = re.compile(
    r"\b(?:fix|fixes|fixed|fixing|bug|bugfix|regressions?|incorrect|incorrectly|wrong|crash|crashes|crashing)\b",
    re.I,
)
EXCLUDE = re.compile(
    r"\b(?:changelog|typo|spelling|lint|black formatting|dependabot|"
    r"release notes|ci workflow|build matrix)\b",
    re.I,
)
TEST = re.compile(
    r"(?:(?:[a-zA-Z0-9_]+/)*(?:tests?|testing)/)?(?:[a-zA-Z0-9_]+/)*(?:test(?:_[a-zA-Z0-9_]+)?|[a-zA-Z0-9_]+_test)[.]py$"
)
MORE = re.compile(r"(?:^|[/_.-])(?:aes|rsa|sha|key|sec|tls|attack)(?:[._/-]|$)", re.I)


def classify(subject, files, module, day, parent):
    impl = re.compile(
        r"(?:src/)?" + re.escape(module) + r"(?:[.]py|/(?:[a-zA-Z0-9_]+/)*[a-zA-Z0-9_]+[.]py)"
    )
    tests = sorted(f for f in files if TEST.fullmatch(f))
    prod = sorted(
        f
        for f in files
        if impl.fullmatch(f)
        and f not in tests
        and not re.search(r"(^|/)(?:conftest[.]py|tests?/|testing/)", f)
    )
    if not parent:
        reason = "no_parent"
    elif not "2021-01-01" <= day <= "2026-12-28":
        reason = "date"
    elif (
        OUTSIDE.search(subject)
        or MORE.search(subject)
        or any(OUTSIDE.search(f) or MORE.search(f) for f in files)
    ):
        reason = "scope"
    elif not tests:
        reason = "no_test"
    elif not prod:
        reason = "no_module"
    else:
        reason = "paired"
    return dict(
        prod=prod,
        tests=tests,
        status=reason,
        correction=bool(reason == "paired" and FIX.search(subject) and not EXCLUDE.search(subject)),
    )


def build(row):
    if row.get("status") != "pinned":
        return []
    module, sha = row["module"], row["sha"]
    repo = HOME / module
    if (
        not module.isidentifier()
        or repo.resolve() != repo
        or not re.fullmatch("[0-9a-f]{40}", sha)
        or git(repo, "rev-parse", "HEAD").decode().strip() != sha
        or (HOME / (module + ".ref")).read_text().strip() != sha
    ):
        raise ValueError("changed historical input")
    args = ("log", "--first-parent", "--max-count=500")
    lines = git(repo, *args, "-z", "--format=%H%x00%s", sha).split(b"\0")
    if lines.pop() != b"" or len(lines) % 2:
        raise ValueError("incomplete subject projection")
    log = git(
        repo,
        *args,
        "--diff-merges=first-parent",
        "--format=%x00%H %cs %P%x00",
        "--name-only",
        "-z",
        sha,
    ).split(b"\0")
    i = 1
    if log[0]:
        raise ValueError("unexpected history")
    rows = []
    for j in range(0, len(lines), 2):
        head, day, *parents = log[i].decode("ascii").split()
        if log[i + 1] or head != lines[j].decode("ascii"):
            raise ValueError("different history order")
        i += 2
        files = []
        while i < len(log) and log[i]:
            raw = log[i] if files else log[i].removeprefix(b"\n")
            files.append(raw.decode("utf-8", "surrogateescape"))
            i += 1
        i += 1
        base = parents[0] if parents else ""
        details = classify(lines[j + 1].decode("utf8", "replace"), files, module, day, base)
        rows.append(dict(lib=module, base=base, head=head, day=day, **details))
    if any(log[i:]) or not rows or rows[0]["head"] != sha:
        raise ValueError("unaccounted history")
    return rows


def catalog():
    if not HEADS or digest(LEDGER) != HEADS:
        raise ValueError("unregistered ledger")
    projects = json.loads(LEDGER.read_bytes())
    if len({p["module"] for p in projects}) != len(projects) or len(projects) != 121:
        raise ValueError("lost source")
    earlier, key = exposure()
    if key != PREVIOUS:
        raise ValueError("prior exposure drift")
    for r in previous.inventory():
        earlier.update((r["head"], r["base"]))
    earlier.discard("")
    with ThreadPoolExecutor(3) as pool:
        rows = [r for group in pool.map(build, projects) for r in group]
    check_history(rows)
    counts = Counter(r["head"] for r in rows)
    for r in rows:
        ids = {r["head"], r["base"]}
        if ids & earlier or any(counts[item] > 1 for item in ids):
            r.update(status="overlap", correction=False)
    return rows, projects


def inventory():
    if digest(INVENTORY) != FROZEN or digest(LEDGER) != HEADS:
        raise ValueError("different history")
    rows = read(INVENTORY)
    check_history(rows)
    return rows


def audit(create):
    rows, projects = catalog()
    if create:
        with INVENTORY.open("x") as f:
            for r in rows:
                print(json.dumps(r, sort_keys=True), file=f)
    if rows != read(INVENTORY) or (not create and digest(INVENTORY) != FROZEN):
        raise ValueError("source projection changed")
    eligible = [r for r in rows if r["correction"]]
    if len(eligible) != len({r["head"] for r in eligible}):
        raise ValueError("duplicate correction")
    controls = [r for r in rows if r["status"] == "no_test" and r["prod"]]
    print(
        json.dumps(
            dict(
                sources=HEADS,
                inventory=digest(INVENTORY),
                selection=hashlib.sha256(
                    json.dumps(sorted(r["head"] for r in eligible)).encode()
                ).hexdigest(),
                listed=len(projects),
                acquisition=Counter(p.get("status", p["decision"]) for p in projects),
                changes=len(rows),
                history=Counter(r["status"] for r in rows),
                corrections=len(eligible),
                correction_projects=len({r["lib"] for r in eligible}),
                control_pool=len(controls),
                control_projects=len({r["lib"] for r in controls}),
                major_recall=None,
                precision=None,
            ),
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("create", "audit"))
    audit(parser.parse_args().action == "create")
