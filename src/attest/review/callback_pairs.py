"""Privately check for repeated consumption of callback results.

Match the callback keyword with a bounded public class decorator in a base
test. Emit two constructor clients with identical data. No source execution,
copied assertion, publication authority, or claim that an iterator is valid.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Iterator, Sequence, Set
from dataclasses import dataclass
from pathlib import Path

from attest.review.index import MAX_INDEXED_FILES, python_files
from attest.review.probe import ProbeSpec, parse_probe
from attest.review.relations import CallPair, _body, _module
from attest.review.usage_traces import _MAX_TOTAL


@dataclass(frozen=True)
class _Pair(CallPair):
    inputs: tuple[ProbeSpec, ProbeSpec]

    def probe(self, arm: int) -> ProbeSpec:
        return self.inputs[arm]


def reads(expr: ast.expr, name: str) -> bool:
    if isinstance(expr, ast.Name):
        return expr.id == name
    return (
        isinstance(expr, (ast.GeneratorExp, ast.ListComp))
        and len(expr.generators) == 1
        and reads(expr.generators[0].iter, name)
    )


def gaps(fn: ast.FunctionDef) -> dict[str, tuple[int, int, int]]:
    result: dict[str, tuple[int, int, int]] = {}
    if len(fn.body) > 256:
        return result
    args = {a.arg for a in fn.args.args + fn.args.kwonlyargs}
    for i, stmt in enumerate(fn.body):
        if not isinstance(stmt, ast.If):
            continue
        for step in stmt.body:
            if not (
                isinstance(step, ast.Assign)
                and len(step.targets) == 1
                and isinstance(step.targets[0], ast.Name)
            ):
                continue
            x = step.targets[0].id
            call = step.value
            if not (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Name)
                and call.func.id in args
            ):
                continue
            if not any(isinstance(v, ast.Name) and v.id == x for v in call.args):
                continue
            traversed = 0
            for use in fn.body[i + 1 :]:
                if isinstance(use, ast.For) and reads(use.iter, x):
                    traversed = use.lineno
                if isinstance(use, ast.Assign) and any(
                    isinstance(n, ast.Name) and n.id == x for n in use.targets
                ):
                    if traversed and isinstance(use.value, ast.ListComp) and reads(use.value, x):
                        result[call.func.id] = (step.lineno, traversed, use.lineno)
                    break
    return result


@dataclass(frozen=True)
class Callback:
    path: str
    root: str
    key: str
    symbol: str
    previous: range
    current: range
    changed: tuple[int, ...]


def _local(source: str) -> dict[str, ast.FunctionDef]:
    out: dict[str, ast.FunctionDef] = {}
    blocked: set[str] = set()
    for fn in ast.parse(source).body:
        if isinstance(fn, ast.FunctionDef):
            if fn.decorator_list or fn.name in out:
                blocked.add(fn.name)
            out[fn.name] = fn
        elif isinstance(fn, ast.AsyncFunctionDef | ast.ClassDef):
            blocked.add(fn.name)
    return {k: v for k, v in out.items() if k not in blocked}


def callback_sites(path: str, base: str, head: str, added: Set[int]) -> list[Callback]:
    root = _module(path).split(".")[0]
    if not root or not added:
        return []
    sites = []
    try:
        old = _local(base)
        for name, fn in _local(head).items():
            if name not in old or not name.isascii():
                continue
            before = old[name]
            new = gaps(fn)
            if not new:
                continue
            prior = gaps(before)
            for key, lines in new.items():
                touched = tuple(sorted(set(lines).intersection(added)))
                if (
                    touched
                    and key.isascii()
                    and len(key) <= 100
                    and not key.startswith("_")
                    and key not in prior
                ):
                    sites.append(Callback(path, root, key, name, _body(before), _body(fn), touched))
    except (SyntaxError, ValueError, RecursionError):
        return []
    return sites


def _decorators(m: ast.Module, root: str, key: str) -> Iterator[tuple[ProbeSpec, ProbeSpec]]:
    aliases = {
        a.asname or a.name
        for stmt in m.body
        if isinstance(stmt, ast.Import)
        for a in stmt.names
        if a.name == root
    }
    for cls in ast.walk(m):
        if (
            not isinstance(cls, ast.ClassDef)
            or len(cls.body) != 1
            or len(cls.decorator_list) != 1
            or cls.bases
            or cls.keywords
        ):
            continue
        arg = cls.body[0]
        deco = cls.decorator_list[0]
        if not (
            isinstance(arg, ast.AnnAssign)
            and isinstance(arg.target, ast.Name)
            and not arg.target.id.startswith("_")
            and arg.target.id.isascii()
            and not arg.value
            and isinstance(arg.annotation, ast.Name)
            and arg.annotation.id in ("int", "str", "bool")
        ):
            continue
        if not (
            isinstance(deco, ast.Call)
            and not deco.args
            and isinstance(deco.func, ast.Attribute)
            and isinstance(deco.func.value, ast.Name)
            and deco.func.value.id in aliases
            and not deco.func.attr.startswith("_")
            and deco.func.attr.isascii()
            and len(deco.keywords) <= 5
        ):
            continue
        kws = {k.arg: k.value for k in deco.keywords if k.arg is not None}
        if key not in kws or len(kws) != len(deco.keywords):
            continue
        fn = kws.pop(key)
        if (
            not isinstance(fn, ast.Lambda)
            or fn.args.defaults
            or fn.args.vararg
            or fn.args.kwarg
            or fn.args.kwonlyargs
            or fn.args.posonlyargs
            or not 1 <= len(fn.args.args) <= 4
        ):
            continue
        use = fn.body
        if not (
            isinstance(use, ast.Call)
            and isinstance(use.func, ast.Name)
            and use.func.id in ("list", "tuple")
            and len(use.args) == 1
            and isinstance(use.args[0], ast.Name)
            and not use.keywords
        ):
            continue
        params = [a.arg for a in fn.args.args]
        if use.args[0].id not in params or not all(
            isinstance(v, ast.Constant) and type(v.value) is bool for v in kws.values()
        ):
            continue
        if not all(k.isascii() and not k.startswith("_") and len(k) <= 100 for k in kws):
            continue
        names = [f"v{i}" for i in range(len(params))]
        expression = f"{use.func.id}({names[params.index(use.args[0].id)]})"
        field = arg.target.id
        value = {"int": "1", "str": "'x'", "bool": "True"}[arg.annotation.id]

        specs = []
        for body in (expression, f"iter({expression})"):
            kw = [f"{k}={v.value!r}" for k, v in kws.items() if isinstance(v, ast.Constant)]
            kw.append(f"{key}=lambda {', '.join(names)}: {body}")
            invoke = f"_api.{deco.func.attr}({', '.join(kw)})(_Sample)({field}={value}).{field}"
            specs.append(
                parse_probe(
                    json.dumps(
                        dict(
                            imports=f"import {root} as _api",
                            setup=f"class _Sample:\n    {field}: {arg.annotation.id}",
                            expression=invoke,
                        )
                    )
                )
            )
        yield specs[0], specs[1]


def callback_pairs(tree: Path, sites: Sequence[Callback]) -> tuple[list[CallPair], bool, int]:
    if not sites:
        return [], False, 0
    files = python_files(tree)
    clipped = len(files) >= MAX_INDEXED_FILES or len(sites) > 4
    unreadable = 0
    total = 0
    for path in files:
        if not (path.name.startswith("test_") or path.name.endswith("_test.py")):
            continue
        try:
            if path.resolve() != path or not path.is_file() or path.stat().st_size > 400_000:
                unreadable += 1
                continue
            source = path.read_bytes()
            total += len(source)
            if total > _MAX_TOTAL:
                return [], True, unreadable
            tree_ast = ast.parse(source.decode("utf-8"))
            for site in sites[:4]:
                specs = next(_decorators(tree_ast, site.root, site.key), None)
                if specs:
                    pair = _Pair(
                        site.path,
                        site.root,
                        site.symbol,
                        "iterator",
                        "base_callback",
                        ("", ""),
                        site.previous,
                        site.current,
                        site.changed,
                        specs,
                    )
                    return [pair], clipped, unreadable
        except (SyntaxError, ValueError, OSError, RecursionError, RuntimeError):
            unreadable += 1
    return [], clipped, unreadable
