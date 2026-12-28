"""Compare an explicitly set public option on an object and its deep copy.

Old examples only supply a constructor literal and a separate observed write to
a typed option. Never transplant a historical test, a state payload or an answer.
Both direct reads must actually show the requested option. A disagreement is
private evidence of behavior, never a determination of the author's intent.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator, Sequence, Set
from dataclasses import dataclass
from pathlib import Path

from attest.review.index import MAX_INDEXED_FILES, python_files
from attest.review.probe import ProbeSpec, hygiene_refusal, parse_probe
from attest.review.relations import CallPair, _module
from attest.review.usage_traces import _MAX_TOTAL, _qualified

_MAX_SITES = 16
_MAX_SOURCE = 400_000


@dataclass(frozen=True)
class StateSite:
    path: str
    name: str
    attribute: str
    sibling: str
    owner: str
    previous: range
    current: range
    changed: tuple[int, ...]


@dataclass(frozen=True)
class StatePair(CallPair):
    inputs: tuple[ProbeSpec, ProbeSpec]
    flag: bool

    def probe(self, arm: int) -> ProbeSpec:
        return self.inputs[arm]


def _public(name: str) -> bool:
    return name.isascii() and name.isidentifier() and not name.startswith("_") and len(name) <= 80


def _classes(tree: ast.Module) -> dict[str, ast.ClassDef]:
    out: dict[str, ast.ClassDef] = {}
    blocked = set()
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and _public(node.name):
            if node.name in out:
                blocked.add(node.name)
            out[node.name] = node
    return {name: node for name, node in out.items() if name not in blocked}


def _span(node: ast.stmt) -> range:
    return range(node.lineno, (node.end_lineno or node.lineno) + 1)


def _methods(cls: ast.ClassDef) -> dict[str, ast.FunctionDef]:
    return {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef)}


def _changed(old: ast.ClassDef, new: ast.ClassDef, added: Set[int]) -> tuple[int, ...]:
    previous = _methods(old)
    lines: set[int] = set()
    for name, fn in _methods(new).items():
        if name not in {"__getstate__", "__setstate__"} or fn.decorator_list:
            continue
        if name in previous and ast.dump(previous[name]) == ast.dump(fn):
            continue
        # A definition executes at import. Count only executable lines in the method.
        for stmt in fn.body:
            if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
                continue
            lines.update(k for k in _span(stmt) if k in added and k > fn.lineno)
    return tuple(sorted(lines))


def state_sites(path: str, base: str, head: str, added: Set[int]) -> list[StateSite]:
    if not _module(path) or not added or not ("__getstate__" in head or "__setstate__" in head):
        return []
    try:
        old = ast.parse(base)
        new = ast.parse(head)
        previous = _classes(old)
        imports = {}
        for stmt in old.body:
            if (
                isinstance(stmt, ast.ImportFrom)
                and stmt.level == 1
                and stmt.module
                and _public(stmt.module)
            ):
                for alias in stmt.names:
                    if _public(alias.name):
                        imports[alias.asname or alias.name] = (stmt.module + ".py", alias.name)
        found = []
        for name, cls in _classes(new).items():
            if name not in previous:
                continue
            before = previous[name]
            changed = _changed(before, cls, added)
            init = _methods(before).get("__init__")
            if not changed or init is None:
                continue
            for op in init.body:
                dest: ast.expr
                if isinstance(op, ast.AnnAssign):
                    dest = op.target
                elif isinstance(op, ast.Assign) and len(op.targets) == 1:
                    dest = op.targets[0]
                else:
                    continue
                if not (
                    isinstance(dest, ast.Attribute)
                    and isinstance(dest.value, ast.Name)
                    and dest.value.id == "self"
                    and _public(dest.attr)
                    and isinstance(op.value, ast.Call)
                    and isinstance(op.value.func, ast.Name)
                    and op.value.func.id in imports
                ):
                    continue
                file, owner = imports[op.value.func.id]
                found.append(
                    StateSite(
                        path, name, dest.attr, file, owner, _span(before), _span(cls), changed
                    )
                )
        return found
    except (RecursionError, SyntaxError, ValueError):
        return []


def _setters(tree: ast.Module, owner: str) -> Iterator[str]:
    cls = _classes(tree).get(owner)
    if cls is None:
        return
    for fn in cls.body:
        if not isinstance(fn, ast.FunctionDef) or not _public(fn.name):
            continue
        if [ast.unparse(x) for x in fn.decorator_list] != [fn.name + ".setter"]:
            continue
        args = fn.args.posonlyargs + fn.args.args
        if len(args) != 2 or args[1].annotation is None:
            continue
        if ast.unparse(args[1].annotation) in {
            "bool",
            "bool | None",
            "None | bool",
            "Optional[bool]",
        }:
            yield fn.name


def _aliases(tree: ast.Module) -> dict[str, str]:
    imports = {}
    blocked = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom) and not stmt.level and stmt.module:
            for alias in stmt.names:
                name = alias.asname or alias.name
                if name in imports:
                    blocked.add(name)
                imports[name] = f"{stmt.module}.{alias.name}"
        elif isinstance(stmt, ast.Import):
            for alias in stmt.names:
                name = alias.asname or alias.name.split(".")[0]
                if name in imports:
                    blocked.add(name)
                imports[name] = alias.name if alias.asname else name
        elif isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            blocked.add(stmt.name)
        else:
            blocked.update(
                n.id
                for n in ast.walk(stmt)
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store | ast.Del)
            )
    return {k: v for k, v in imports.items() if k not in blocked}


def _clients(
    tree: ast.Module, examples: dict[str, str | None], settings: dict[tuple[str, str], bool | None]
) -> None:
    imports = _aliases(tree)
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef) or not fn.name.startswith("test"):
            continue
        local = set()
        for node in ast.walk(fn):
            if isinstance(node, ast.arg):
                local.add(node.arg)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store | ast.Del):
                local.add(node.id)
            elif isinstance(node, ast.alias):
                local.add(node.asname or node.name.split(".")[0])
        names = {name: ref for name, ref in imports.items() if name not in local}
        bound: dict[str, str] = {}
        for stmt in fn.body:
            if not isinstance(stmt, ast.Assign | ast.Expr | ast.Assert):
                bound.clear()
                continue
            for expr in ast.walk(stmt):
                if not isinstance(expr, ast.Call) or expr.keywords or len(expr.args) != 1:
                    continue
                arg = expr.args[0]
                key = _qualified(expr.func, names)
                if (
                    key in examples
                    and examples[key] is None
                    and isinstance(arg, ast.Constant)
                    and isinstance(arg.value, str)
                    and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 .!<=>+,_-]{0,71}", arg.value)
                ):
                    examples[key] = arg.value
            if any(isinstance(n, ast.NamedExpr) for n in ast.walk(stmt)):
                bound.clear()
                continue
            if not isinstance(stmt, ast.Assign):
                continue
            if len(stmt.targets) != 1:
                bound.clear()
                continue
            dest = stmt.targets[0]
            if isinstance(dest, ast.Name) and isinstance(stmt.value, ast.Call):
                bound[dest.id] = _qualified(stmt.value.func, names)
            elif (
                isinstance(dest, ast.Attribute)
                and isinstance(dest.value, ast.Name)
                and isinstance(stmt.value, ast.Constant)
                and type(stmt.value.value) is bool
            ):
                option = (bound.get(dest.value.id, ""), dest.attr)
                if option in settings and settings[option] is None:
                    settings[option] = stmt.value.value
            else:
                bound.clear()


def _make(site: StateSite, option: str, flag: bool, example: str) -> StatePair | None:
    module = _module(site.path)
    access = f".{site.attribute}.{option}"
    setup = f"_item = _subject({example!r})\n_item{access} = {flag}"
    specs = []
    for expr in ("_item", "_duplicate(_item)"):
        payload = dict(
            imports=(
                f"from {module} import {site.name} as _subject\n"
                "from copy import deepcopy as _duplicate"
            ),
            setup=setup,
            expression=expr + access,
        )
        spec = parse_probe(json.dumps(payload))
        if hygiene_refusal(spec):
            return None
        specs.append(spec)
    return StatePair(
        site.path,
        module,
        site.name,
        "copy",
        "base_copy",
        ("", ""),
        site.previous,
        site.current,
        site.changed,
        (specs[0], specs[1]),
        flag,
    )


def state_pairs(root: Path, sites: Sequence[StateSite]) -> tuple[list[CallPair], bool, int]:
    if not sites:
        return [], False, 0
    failures = 0
    clipped = len(sites) > _MAX_SITES
    total = 0
    choices = []
    settings: dict[tuple[str, str], bool | None] = {}
    examples: dict[str, str | None] = {}

    def read(file: Path) -> ast.Module | None:
        nonlocal total, failures, clipped
        try:
            if file.resolve() != file or not file.is_file() or file.stat().st_size > _MAX_SOURCE:
                failures += 1
                return None
            raw = file.read_bytes()
            total += len(raw)
            if total > _MAX_TOTAL:
                clipped = True
                return None
            return ast.parse(raw.decode("utf8"))
        except (SyntaxError, ValueError, RecursionError, OSError, RuntimeError):
            failures += 1
            return None

    for site in sites[:_MAX_SITES]:
        owner_path = Path(site.path).with_name(site.sibling).as_posix()
        tree = read(root / owner_path)
        if tree is None:
            continue
        owner = _module(owner_path) + "." + site.owner
        subject = _module(site.path) + "." + site.name
        try:
            for option in _setters(tree, site.owner):
                choices.append((site, subject, owner, option))
                settings[(owner, option)] = None
                examples[subject] = None
        except (ValueError, RecursionError):
            failures += 1
    if not choices:
        return [], clipped, failures
    files = python_files(root)
    clipped |= len(files) >= MAX_INDEXED_FILES
    for file in files:
        if total > _MAX_TOTAL:
            break
        if not (file.name.startswith("test_") or file.name.endswith("_test.py")):
            continue
        tree = read(file)
        if tree is None:
            continue
        try:
            _clients(tree, examples, settings)
        except (RecursionError, ValueError):
            failures += 1
    for site, subject, owner, option in choices:
        flag = settings[(owner, option)]
        example = examples[subject]
        if flag is None or example is None:
            continue
        try:
            pair = _make(site, option, flag, example)
        except (RecursionError, ValueError):
            failures += 1
            continue
        if pair:
            return [pair], clipped, failures
    return [], clipped, failures
