"""Local initial review drafts. This controller does not produce votes or send packets."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import secrets
from collections import Counter

import history_inputs as src
import history_oracles as h
import history_pairing as prior
import maintenance_catalog as catalog
import maintenance_pairing as pairing

BASE = src.BASE.parent / "whole-change-packets"
RUBRIC = src.ROOT / "benchmarks/studies/blind-review/protocol.md"
SECOND = "6cb25a040da84ceca32ea62fec53f51f6c6f32da64aabb420c9068fcc4c9913d"
LOCK = "a7a07d0e9937da5ade0b27fd6fe8ce3761be8a30c3723cefdf5f13f48f447d13"
MAX_BYTES = 32 * 1024 * 1024
SIDES = ("a", "b")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(obj):
    return (json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def packet(diff):
    note = None
    if not diff:
        note = "no_text"
    elif b"\x00" in diff or re.search(rb"(?m)^Binary files .* differ$", diff):
        note = "binary"
    try:
        content = diff.decode("utf8")
    except UnicodeDecodeError:
        content = None
        note = "encoding"

    def emit():
        return encode(dict(change=content, complete_text=note is None, limitation=note))

    if len(diff) > MAX_BYTES or len(emit()) > MAX_BYTES:
        content = None
        note = "size"
    return emit()


def material(rows, rubric):
    content = dict(rows)
    if (
        not rubric
        or not rows
        or len(content) != len(rows)
        or len(set(content.values())) != len(rows)
    ):
        raise ValueError("empty or duplicated assignment")
    if any(not value or len(value) > MAX_BYTES for value in content.values()):
        raise ValueError("invalid packet size")
    return content


def write_drafts(root, rows, rubric):
    content = material(rows, rubric)
    if root.resolve() != root:
        raise ValueError("indirect root")
    root.mkdir(mode=0o700)
    table = []
    for key, data in content.items():
        table.append(
            dict(
                key=key,
                packet=digest(data),
                case=secrets.token_hex(32),
                a=secrets.token_hex(32),
                b=secrets.token_hex(32),
            )
        )
    ids = [r[k] for r in table for k in ("case", *SIDES)]
    if len(set(ids)) != len(ids):
        raise ValueError("reused identifier")
    orders = {}
    for side in SIDES:
        view = root / side
        view.mkdir(mode=0o700)
        randomized = table.copy()
        secrets.SystemRandom().shuffle(randomized)
        orders[side] = [r[side] for r in randomized]
        (view / "order.json").write_bytes(encode(orders[side]))
        (view / "rubric.md").write_bytes(rubric)
        for r in randomized:
            with (view / r[side]).open("xb") as out:
                out.write(content[r["key"]])
    with (root / "controller.json").open("xb") as out:
        out.write(encode(dict(orders=orders, rows=table, rubric=digest(rubric))))


def read(path):
    if (
        path.resolve() != path
        or not path.is_file()
        or path.stat().st_size > MAX_BYTES
        or path.stat().st_nlink != 1
    ):
        raise ValueError("invalid artifact")
    return path.read_bytes()


def verify(root, rows, rubric):
    content = material(rows, rubric)
    if root.resolve() != root or {p.name for p in root.iterdir()} != {"controller.json", *SIDES}:
        raise ValueError("unexpected draft artifacts")
    raw = read(root / "controller.json")
    meta = json.loads(raw)
    if (
        set(meta) != {"rows", "orders", "rubric"}
        or raw != encode(meta)
        or meta["rubric"] != digest(rubric)
        or set(meta["orders"]) != set(SIDES)
    ):
        raise ValueError("different review protocol")
    seen = set()
    table = meta["rows"]
    for record, (key, value) in zip(table, rows, strict=True):
        if (
            set(record) != {"key", "packet", "case", *SIDES}
            or record["key"] != key
            or record["packet"] != digest(value)
        ):
            raise ValueError("wrong assignment")
        for k in ("case", *SIDES):
            token = record[k]
            if not re.fullmatch("[a-f0-9]{64}", token) or token in seen:
                raise ValueError("invalid or repeated identifier")
            seen.add(token)
    for side in SIDES:
        view = root / side
        order = meta["orders"][side]
        if sorted(order) != sorted(r[side] for r in table):
            raise ValueError("changed roster")
        if (
            view.resolve() != view
            or not view.is_dir()
            or {p.name for p in view.iterdir()} != {"rubric.md", "order.json", *order}
        ):
            raise ValueError("different bundle")
        if read(view / "order.json") != encode(order) or read(view / "rubric.md") != rubric:
            raise ValueError("changed draft")
        for record in table:
            if read(view / record[side]) != content[record["key"]]:
                raise ValueError("different input")
    return dict(
        controller=digest(raw),
        rubric=digest(rubric),
        changes=len(rows),
        copies=len(SIDES) * len(rows),
    )


def sources():
    if src.digest(prior.OUT) != pairing.OLD or src.digest(pairing.OUT) != SECOND:
        raise ValueError("unregistered ledger")
    seen = set()
    rows = []
    projects = set()
    for root, path in [(src.BASE, prior.OUT), (catalog.HOME, pairing.OUT)]:
        data = h.load(path)
        count, libs = pairing.verify(data)
        if libs & projects or not count:
            raise ValueError("empty group or reused project")
        projects.update(libs)
        for group in ("boundaries", "controls"):
            for row in data[group]:
                if row["state"] != "paired":
                    continue
                repo = root / row["lib"]
                base, head = row["base"], row["head"]
                if (
                    repo.resolve() != repo
                    or seen & {base, head}
                    or src.git(repo, "rev-parse", head + "^").decode().strip() != base
                ):
                    raise ValueError("unregistered or repeated versions")
                seen.update((base, head))
                change = src.git(
                    repo,
                    "diff",
                    "--no-ext-diff",
                    "--no-textconv",
                    "--no-renames",
                    "--no-color",
                    "--src-prefix=a/",
                    "--dst-prefix=b/",
                    "--full-index",
                    "--unified=10000000",
                    base,
                    head,
                    "--",
                )
                key = digest(encode([row["lib"], base, head]))
                rows.append((key, packet(change)))
    return rows, len(projects)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "audit"))
    action = parser.parse_args().action
    rows, projects = sources()
    rubric = RUBRIC.read_bytes()
    if action == "prepare":
        write_drafts(BASE, rows, rubric)
    report = verify(BASE, rows, rubric)
    if action == "audit" and report["controller"] != LOCK:
        raise ValueError("changed private link table")
    report.update(
        paired_ledgers=[pairing.OLD, SECOND],
        projects=projects,
        limitations=Counter(
            json.loads(value)["limitation"] or "complete_text" for _, value in rows
        ),
        votes=0,
        delivered=0,
        major_recall=None,
        precision=None,
    )
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
