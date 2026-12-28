"""Offline development recipes for deep copy behavior after changing state hooks."""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass
from pathlib import Path

from attest.review.index import MAX_INDEXED_FILES, python_files
from attest.review.probe import ProbeSpec, hygiene_refusal, parse_probe
from attest.review.relations import CallPair, _module
from attest.review.usage_traces import _imports, _qualified


@dataclass(frozen=True)
class Site:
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

    def probe(self, arm: int) -> ProbeSpec:
        return self.inputs[arm]


def public(name):
    return name.isascii() and name.isidentifier() and not name.startswith("_") and len(name) <= 80


def classes(tree):
    found = {}
    for cls in tree.body:
        if isinstance(cls, ast.ClassDef) and public(cls.name):
            found[cls.name] = None if cls.name in found else cls
    return {k: v for k, v in found.items() if v}


def span(node):
    return range(node.lineno, (node.end_lineno or node.lineno) + 1)


def members(cls):
    return {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef)}


def hooks(previous, current, added):
    old = members(previous)
    for name, fn in members(current).items():
        if name not in {"__getstate__", "__setstate__"} or fn.decorator_list:
            continue
        if name not in old or ast.dump(old[name]) != ast.dump(fn):
            yield from set(span(fn)) & added


def sites(path, base, head, added):
    if not _module(path) or not added:
        return []
    try:
        old = ast.parse(base)
        new = ast.parse(head)
    except (ValueError, SyntaxError, RecursionError):
        return []
    previous = classes(old)
    sources = {}
    for item in old.body:
        if (
            isinstance(item, ast.ImportFrom)
            and item.level == 1
            and item.module
            and public(item.module)
        ):
            for alias in item.names:
                if public(alias.name):
                    sources[alias.asname or alias.name] = (item.module + ".py", alias.name)
    found = []
    for name, cls in classes(new).items():
        if name not in previous:
            continue
        before = previous[name]
        changed = tuple(sorted(hooks(before, cls, added)))
        init = members(before).get("__init__")
        if not changed or init is None:
            continue
        for stmt in init.body:
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                dest = stmt.targets[0]
            elif isinstance(stmt, ast.AnnAssign):
                dest = stmt.target
            else:
                continue
            if not (
                isinstance(dest, ast.Attribute)
                and isinstance(dest.value, ast.Name)
                and dest.value.id == "self"
                and public(dest.attr)
                and isinstance(stmt.value, ast.Call)
                and isinstance(stmt.value.func, ast.Name)
                and stmt.value.func.id in sources
            ):
                continue
            sibling, owner = sources[stmt.value.func.id]
            found.append(
                Site(path, name, dest.attr, sibling, owner, span(before), span(cls), changed)
            )
    return found


def setters(tree, owner):
    c = classes(tree).get(owner)
    if not c:
        return
    for fn in c.body:
        if not isinstance(fn, ast.FunctionDef) or not public(fn.name):
            continue
        if [ast.unparse(n) for n in fn.decorator_list] != [fn.name + ".setter"]:
            continue
        args = fn.args.posonlyargs + fn.args.args
        if len(args) != 2 or args[1].annotation is None:
            continue
        if ast.unparse(args[1].annotation) in (
            "bool",
            "bool | None",
            "None | bool",
            "Optional[bool]",
        ):
            yield fn.name


def consumers(tree, examples, values):
    names = _imports(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and len(node.args) == 1 and not node.keywords:
            arg = node.args[0]
            if (
                isinstance(arg, ast.Constant)
                and isinstance(arg.value, str)
                and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 .!<=>+,_-]{0,71}", arg.value)
            ):
                key = _qualified(node.func, names)
                if key in examples:
                    examples[key].setdefault(arg.value, None)
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if (
                isinstance(target, ast.Attribute)
                and target.attr in values
                and isinstance(node.value, ast.Constant)
                and type(node.value.value) is bool
            ):
                values[target.attr].setdefault(node.value.value, None)


def pair(site, setting, flag, example):
    mod = _module(site.path)
    access = f".{site.attribute}.{setting}"
    setup = f"_item = _subject({example!r})\n_item{access} = {flag}"
    inputs = []
    for target in ("_item", "_duplicate(_item)"):
        payload = dict(
            imports=(
                f"from {mod} import {site.name} as _subject\n"
                "from copy import deepcopy as _duplicate"
            ),
            setup=setup,
            expression=target + access,
        )
        spec = parse_probe(json.dumps(payload))
        if hygiene_refusal(spec):
            return None
        inputs.append(spec)
    return StatePair(
        site.path,
        mod,
        site.name,
        "copy",
        "base_client",
        ("", ""),
        site.previous,
        site.current,
        site.changed,
        tuple(inputs),
    )


def candidates(root: Path, items: list[Site]):
    if not items:
        return [], False, 0
    errors = 0
    clipped = len(items) > 16
    choices = []
    values = {}
    examples = {}
    for site in items[:16]:
        file = (root / site.path).with_name(site.sibling)
        try:
            if file.resolve() != file or not file.is_file() or file.stat().st_size > 400_000:
                errors += 1
                continue
            module = ast.parse(file.read_bytes().decode("utf8"))
            key = _module(site.path) + "." + site.name
            for setting in setters(module, site.owner):
                choices.append((site, key, setting))
                values.setdefault(setting, {})
                examples.setdefault(key, {})
        except (OSError, ValueError, SyntaxError, RecursionError, RuntimeError):
            errors += 1
    if not choices:
        return [], clipped, errors
    files = python_files(root)
    clipped |= len(files) >= MAX_INDEXED_FILES
    total = 0
    for f in files:
        if not (f.name.startswith("test_") or f.name.endswith("_test.py")):
            continue
        try:
            if f.resolve() != f or not f.is_file() or f.stat().st_size > 400_000:
                errors += 1
                continue
            content = f.read_bytes()
            total += len(content)
            if total > 4_000_000:
                clipped = True
                break
            consumers(ast.parse(content.decode("utf8")), examples, values)
        except (OSError, ValueError, SyntaxError, RecursionError, RuntimeError):
            errors += 1
    found = []
    for site, key, setting in choices:
        for val in values[setting]:
            for example in examples[key]:
                if len(found) >= 2:
                    return found, True, errors
                target = pair(site, setting, val, example)
                if target:
                    found.append(target)
    return found, clipped, errors
