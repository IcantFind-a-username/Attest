"""R-01 diagnostics only. Never use lexical mentions as binding evidence."""

from __future__ import annotations

import ast
import json
import tempfile
from collections import Counter
from pathlib import Path

import joint_policy as j
from container_pairing import _digest
from forward_replay import changes
from runtime_contract_shadow import archive

from attest.review import usage_traces as u


def inventory(repo, pair, root):
    try:
        archive(repo, pair.base, root)
    except ValueError:
        return dict(stage="archive", anchors=0)
    sites = changes(repo, pair, root)
    symbols = {s for change in sites for s in change.symbols}
    stat = dict(anchors=len(sites), symbols=len(symbols))
    if not sites:
        return dict(stage="no_anchor", **stat)
    if not symbols:
        return dict(stage="no_symbol", **stat)
    names = set()
    docs = 0
    kinds = set()
    errors = 0
    for path in sorted({t.path for t in sites}):
        file = root / path
        module = u._module(path)
        if not module or file.stat().st_size > u._MAX_BYTES:
            continue
        try:
            tree = ast.parse(file.read_bytes().decode("utf-8"))
        except (SyntaxError, ValueError, RecursionError):
            errors += 1
            continue
        for site in sites:
            if path != site.path:
                continue
            for subject in u._subjects(site, module, tree):
                names.add(subject.name)
                kinds.add(subject.kind)
                docs += int(">>>" in (ast.get_docstring(subject.function) or ""))
    files = u.python_files(root)
    read = visited = size = hits = mentioned = literal = 0
    for test in files:
        if not (test.name.startswith("test_") or test.name.endswith("_test.py")):
            continue
        visited += 1
        if test.resolve() != test or not test.is_file() or test.stat().st_size > u._MAX_BYTES:
            errors += 1
            continue
        size += test.stat().st_size
        if size > u._MAX_TOTAL:
            break
        try:
            tree = ast.parse(test.read_bytes().decode("utf-8"))
        except (SyntaxError, ValueError, RecursionError):
            errors += 1
            continue
        read += 1
        for n in ast.walk(tree):
            if isinstance(n, (ast.Name, ast.Attribute)):
                token = n.id if isinstance(n, ast.Name) else n.attr
                mentioned += int(token in symbols)
            if not isinstance(n, ast.Call):
                continue
            f = n.func
            token = (
                f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
            )
            if token in names:
                hits += 1
                literal += int(u._bind_literals(n, {}) is not None)
    stage = (
        "no_subject"
        if not names
        else "no_test"
        if not read
        else "no_same_name"
        if not hits
        else "non_literal"
        if not literal
        else "literal_shape"
    )
    return dict(
        stage=stage,
        **stat,
        doctest=docs,
        kinds=sorted(kinds),
        names=len(names),
        lexical_mentions=mentioned,
        same_name=hits,
        literal=literal,
        visited=visited,
        read=read,
        errors=errors,
        clipped=size > u._MAX_TOTAL or len(files) >= u.MAX_INDEXED_FILES,
    )


def main():
    groups = j.cohort()
    data = []
    for p, row in zip(groups, j.read(j.FROZEN_PLAN), strict=True):
        repo = j.traces.location(j.source(groups[p])) / p.library / "repo"
        with tempfile.TemporaryDirectory() as d:
            stat = inventory(repo, p, Path(d).resolve() / "base")
        data.append(
            dict(
                key=_digest(p.head),
                library=p.library,
                group=groups[p],
                planned=bool(row["jobs"]),
                **stat,
            )
        )
    result = {}
    for group in sorted(set(groups.values())):
        rows = [r for r in data if r["group"] == group and not r["planned"]]
        result[group] = dict(
            empty=len(rows),
            stages=Counter(r["stage"] for r in rows),
            docstrings=sum(bool(r.get("doctest")) for r in rows),
            lexical=sum(bool(r.get("lexical_mentions")) for r in rows),
            unreadable=sum(bool(r.get("errors")) for r in rows),
        )
    print(json.dumps(dict(plan=j.FROZEN_PLAN, empty=result, items=data), sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
