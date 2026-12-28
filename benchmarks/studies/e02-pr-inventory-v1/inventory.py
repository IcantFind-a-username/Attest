"""Measure overlap from pinned metadata. No product, labels, or project source."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import tarfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BASE = "5ecbdb769ae78cff0a86fb44bde72c6de65fb8b4"
SOURCES = {
    "SWRench": (
        "67ae1d4395ac05f800d62b0e13678eadeb9fa5c7",
        "data/swr_datasets_d5c5.jsonl",
        "35313bdf6ed2edb3eb7792e672732c294478ed46",
    ),
    "ReviewBench": (
        "64281f31df0863f584544d481463d9efe14d8dfb",
        "corpus/manifest.json",
        "c12d9f760bd4d79965e5870eb860cbcf78c07c9a",
    ),
}


def git(repo: Path, *args: str) -> bytes:
    return subprocess.check_output(
        ["git", "-C", str(repo), *args],
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
    )


def blob(name: str) -> bytes:
    repo = ROOT / ".attest" / "corpora" / "metadata-85995" / name
    rev, path, key = SOURCES[name]
    if repo.resolve() != repo or git(repo, "rev-parse", f"{rev}:{path}").decode().strip() != key:
        raise ValueError("unexpected metadata")
    return git(repo, "cat-file", "blob", key)


def record(repo: str, number: int, base: str, heads: list[str]) -> dict:
    if (
        not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo)
        or type(number) is not int
        or number < 1
    ):
        raise ValueError("invalid PR identity")
    if not heads or not all(re.fullmatch("[a-f0-9]{40}", h) for h in (base, *heads)):
        raise ValueError("invalid revision metadata")
    return {"repo": repo.lower(), "number": number, "base": base, "commits": heads}


def project(name: str, raw: bytes) -> list[dict]:
    if name == "SWRench":
        result = []
        for line in io.BytesIO(raw):
            obj = json.loads(line)
            prefix, _, pr = obj["instance_id"].rpartition("-")
            if prefix.lower() != obj["repo"].lower().replace("/", "__"):
                raise ValueError("inconsistent instance")
            result.append(
                record(
                    obj["repo"],
                    int(pr),
                    obj["base_commit"],
                    [commit["sha"] for commit in obj["pr_commits"]],
                )
            )
        if len(result) != 1000:
            raise ValueError("incomplete rows")
        return result
    if name != "ReviewBench":
        raise ValueError("unknown source")
    rows = json.loads(raw)
    if len(rows) != 219:
        raise ValueError("incomplete manifest")
    return [
        record(r["nwo"], r["pr_number"], r["base"], [r["head"]])
        for r in rows
        if r["language"] == "Python"
    ]


def inventory() -> dict:
    split = json.loads(
        git(ROOT, "show", f"{BASE}:benchmarks/attest-v2/splits/swebench-verified-v1.json")
    )
    if (len(split["dev"]), len(split["held_out"])) != (99, 401):
        raise ValueError("changed reference split")
    refs = {}
    for name in ("dev", "held_out"):
        for value in split[name]:
            repo, _, pr = value.lower().rpartition("-")
            refs[repo.replace("__", "/"), int(pr)] = name
    if len(refs) != 500:
        raise ValueError("incomplete identities")
    # Check full revision tokens and slugs only. Do not emit old evidence text.
    with tarfile.open(
        fileobj=io.BytesIO(git(ROOT, "archive", BASE, "benchmarks", "scripts", "docs"))
    ) as archive:
        history = b"\n".join(archive.extractfile(f).read() for f in archive if f.isfile()).lower()
    known = set(re.findall(rb"(?<![0-9a-f])[a-f0-9]{40}(?![0-9a-f])", history))
    counts = {}
    edges = Counter()
    by_repo = set()
    prior = {repo for repo, n in refs}
    for name in SOURCES:
        data = blob(name)
        rows = project(name, data)
        ids = [(r["repo"], r["number"]) for r in rows]
        edges.update(ids)
        repos = {repo for repo, _ in ids}
        by_repo |= repos
        prior_sha = sum(
            any(x.encode() in known for x in (row["base"], *row["commits"])) for row in rows
        )
        serialized = json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()
        counts[name] = dict(
            rows=len(rows),
            unique_prs=len(set(ids)),
            repos=len(repos),
            prior_split_repos=len(prior & repos),
            slug_seen_repos=sum(r.encode() in history for r in repos),
            prior_split=dict(Counter(refs.get(key, "unmatched") for key in ids)),
            full_revision_seen=prior_sha,
            multi_commit_records=sum(len(x["commits"]) > 1 for x in rows),
            repeated_commit_ids=sum(
                v > 1 for v in Counter(x for row in rows for x in set(row["commits"])).values()
            ),
            raw_sha256=hashlib.sha256(data).hexdigest(),
            projection_sha256=hashlib.sha256(serialized).hexdigest(),
        )
    return {
        "baseline": BASE,
        "sources": counts,
        "unique_prs": len(edges),
        "unique_repos": len(by_repo),
        "repeated_prs": sum(v > 1 for v in edges.values()),
        "qualified_cases": 0,
        "product_runs": 0,
    }


if __name__ == "__main__":
    print(json.dumps(inventory(), sort_keys=True, indent=2))
