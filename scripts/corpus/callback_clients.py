"""D-293, offline only. Check for repeated consumption of callback results.

Match the callback keyword with a bounded public class decorator in a base
test. Emit two constructor clients with identical data. No source execution,
copied assertion, publication authority, or claim that an iterator is valid.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from attest.review.index import python_files
from attest.review.probe import ProbeSpec, parse_probe
from attest.review.relations import CallPair, _body, _module


@dataclass(frozen=True)
class ClientPair(CallPair):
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


def gaps(fn: ast.FunctionDef) -> dict[str, int]:
    result = {}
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
            traversed = False
            for use in fn.body[i + 1 :]:
                if isinstance(use, ast.For) and reads(use.iter, x):
                    traversed = True
                if isinstance(use, ast.Assign) and any(
                    isinstance(n, ast.Name) and n.id == x for n in use.targets
                ):
                    if traversed and isinstance(use.value, ast.ListComp) and reads(use.value, x):
                        result[call.func.id] = step.lineno
                    break
    return result


def new_gaps(
    path: str, old: str, new: str, lines: set[int]
) -> Iterator[tuple[str, str, ast.FunctionDef, ast.FunctionDef, tuple[int, ...]]]:
    root = _module(path).split(".")[0]
    if not root:
        return
    old_by_name = {f.name: f for f in ast.parse(old).body if isinstance(f, ast.FunctionDef)}
    for current in ast.parse(new).body:
        if not isinstance(current, ast.FunctionDef) or current.name not in old_by_name:
            continue
        prior = old_by_name[current.name]
        touched = tuple(sorted(x for x in lines if x in _body(current)))
        if not touched:
            continue
        for key, line in gaps(current).items():
            if (
                key not in gaps(prior)
                and line in touched
                and key.isascii()
                and not key.startswith("_")
            ):
                yield root, key, prior, current, touched


def decorators(tree: Path, root: str, key: str) -> Iterator[tuple[ProbeSpec, ProbeSpec]]:
    for path in python_files(tree):
        if (
            not path.name.startswith("test_")
            or path.resolve() != path
            or path.stat().st_size > 400000
        ):
            continue
        try:
            m = ast.parse(path.read_bytes())
        except (ValueError, RecursionError, SyntaxError):
            continue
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
            kws = {k.arg: k.value for k in deco.keywords}
            if key not in kws or None in kws or len(kws) != len(deco.keywords):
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
            if not all(k.isascii() and not k.startswith("_") for k in kws):
                continue
            names = [f"v{i}" for i in range(len(params))]
            expression = f"{use.func.id}({names[params.index(use.args[0].id)]})"
            field = arg.target.id
            value = {"int": "1", "str": "'x'", "bool": "True"}[arg.annotation.id]

            specs = []
            for body in (expression, f"iter({expression})"):
                kw = [f"{k}={v.value}" for k, v in kws.items()]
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
