"""Fill free relation slots with calls extracted from the merge base's own tests."""

from __future__ import annotations

import ast
from bisect import bisect_left
from collections.abc import Sequence, Set
from dataclasses import dataclass
from pathlib import Path

from attest.review.iterable_examples import iterator_example
from attest.review.relations import CallPair, _body, _functions, _module
from attest.review.usage_traces import Target, usage_traces


@dataclass(frozen=True)
class Window:
    target: Target
    previous: ast.FunctionDef
    current: ast.FunctionDef
    changed: tuple[int, ...]


def windows(path: str, base: str, head: str, added: Set[int]) -> list[Window]:
    """Only intersect changed bodies present on both sides. Never inspect a head test."""
    if not _module(path) or not added:
        return []
    try:
        lines = sorted(added)
        old = _functions(base)
        found = []
        for name, fn in _functions(head).items():
            previous = old.get(name)
            if not previous or previous.decorator_list or fn.decorator_list:
                continue
            body = _body(fn)
            touched = tuple(lines[bisect_left(lines, body.start) : bisect_left(lines, body.stop)])
            if touched:
                target = Target(path, touched[0], (name,))
                found.append(Window(target, previous, fn, touched))
        return found
    except (SyntaxError, ValueError, RecursionError):
        return []


def from_clients(
    base_tree: Path, changes: Sequence[Window], existing: Sequence[CallPair]
) -> tuple[list[CallPair], bool, int]:
    """Use only direct calls. Rebind both signatures and rebuild both arms from literals."""
    used = {(p.path, p.symbol) for p in existing if p.family == "iterator"}
    by_target = {w.target: w for w in changes if (w.target.path, w.current.name) not in used}
    if not by_target:
        return [], False, 0
    planned = usage_traces(base_tree, by_target)
    pairs = []
    for usage in planned.calls:
        w = by_target[usage.target]
        path, name = w.target.path, w.current.name
        if usage.source != "base_function" or (path, name) in used:
            continue
        try:
            call = ast.parse(usage.spec.expression, mode="eval").body
            if (
                not isinstance(call, ast.Call)
                or not isinstance(call.func, ast.Name)
                or call.func.id != "_subject"
            ):
                continue
            suggestion = iterator_example(w.previous, w.current, client=call)
        except (SyntaxError, ValueError, RecursionError):
            continue
        if suggestion is None:
            continue
        basis, first, second = suggestion
        pairs.append(
            CallPair(
                path,
                _module(path),
                name,
                "iterator",
                basis,
                (f"{name}({first})", f"{name}({second})"),
                _body(w.previous),
                _body(w.current),
                w.changed,
            )
        )
        used.add((path, name))
    return pairs, planned.clipped, planned.unreadable
