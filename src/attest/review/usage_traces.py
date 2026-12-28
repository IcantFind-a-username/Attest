"""Distil calls from old clients, without running a test or taking its answers.

R-01 experimental input supply. Import resolution and binding are hints for
discovery only. No inferred path or generated variant establishes a contract.
"""

from __future__ import annotations

import ast
import json
import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path

from attest.review.index import MAX_INDEXED_FILES, python_files
from attest.review.iterable_examples import _bind, _iterator_allowed
from attest.review.probe import ProbeRefused, ProbeSpec, parse_probe
from attest.review.relations import _module

_LIMIT = 6
_MAX_ROWS = 8
_MAX_SITES = 1024
_MAX_BYTES = 512_000
_MAX_TOTAL = 4_000_000


@dataclass(frozen=True, order=True)
class Target:
    path: str
    line: int
    symbols: tuple[str, ...]


@dataclass(frozen=True)
class Usage:
    target: Target
    source: str
    spec: ProbeSpec


@dataclass(frozen=True)
class UsagePlan:
    calls: tuple[Usage, ...]
    clipped: bool
    unreadable: int


@dataclass(frozen=True)
class _Subject:
    target: Target
    module: str
    name: str
    function: ast.FunctionDef
    kind: str


def _subjects(target: Target, module: str, tree: ast.Module) -> Iterator[_Subject]:
    """Also follow simple single inheritance inside one source file."""
    classes = {c.name: c for c in tree.body if isinstance(c, ast.ClassDef)}
    for node in tree.body:
        if (
            isinstance(node, ast.FunctionDef)
            and node.name in target.symbols
            and not node.name.startswith("_")
            and not node.decorator_list
        ):
            yield _Subject(target, module, node.name, node, "function")
        if not isinstance(node, ast.ClassDef) or node.name.startswith("_"):
            continue
        owner = node
        seen: set[str] = set()
        overridden: set[str] = set()
        while owner.name not in seen:
            seen.add(owner.name)
            for method in owner.body:
                if not isinstance(method, ast.FunctionDef) or method.name in overridden:
                    continue
                overridden.add(method.name)
                if owner.name not in target.symbols or method.name not in target.symbols:
                    continue
                if method.name == "__init__":
                    kind = "constructor"
                elif method.name.startswith("_"):
                    continue
                elif not method.decorator_list:
                    kind = "method"
                elif [ast.unparse(d) for d in method.decorator_list] == ["property"]:
                    kind = "property"
                else:
                    continue
                yield _Subject(target, module, node.name, method, kind)
            if len(owner.bases) != 1 or not isinstance(owner.bases[0], ast.Name):
                break
            parent = classes.get(owner.bases[0].id)
            if not parent:
                break
            owner = parent


def _imports(tree: ast.Module) -> dict[str, str]:
    result: dict[str, str] = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom) and not stmt.level and stmt.module:
            for alias in stmt.names:
                result[alias.asname or alias.name] = f"{stmt.module}.{alias.name}"
        elif isinstance(stmt, ast.Import):
            for alias in stmt.names:
                root = alias.name.split(".")[0]
                result[alias.asname or root] = alias.name if alias.asname else root
    return result


def _qualified(func: ast.expr, imports: dict[str, str]) -> str:
    if isinstance(func, ast.Name):
        return imports.get(func.id, "")
    if isinstance(func, ast.Attribute):
        return _qualified(func.value, imports) + "." + func.attr
    return ""


def _literal(node: ast.expr, depth: int = 0) -> bool:
    if isinstance(node, ast.Constant):
        val = node.value
        if isinstance(val, (str, bytes)):
            return len(val) <= 80 and val.isascii()
        return (
            val is None
            or type(val) is bool
            or (type(val) is int and abs(val) <= 100_000)
            or (type(val) is float and math.isfinite(val) and abs(val) <= 100_000)
        )
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return (
            isinstance(node.operand, ast.Constant)
            and type(node.operand.value) in (int, float)
            and _literal(node.operand)
        )
    if depth < 2 and isinstance(node, (ast.List, ast.Tuple)):
        return len(node.elts) <= 16 and all(_literal(n, depth + 1) for n in node.elts)
    return False


def _rows(fn: ast.FunctionDef) -> Iterator[dict[str, ast.expr]]:
    """At most one literal parametrization. Ignore fixture and computed rows."""
    if not fn.decorator_list:
        yield {}
        return
    if len(fn.decorator_list) != 1:
        return
    dec = fn.decorator_list[0]
    if not (
        isinstance(dec, ast.Call)
        and ast.unparse(dec.func) == "pytest.mark.parametrize"
        and not dec.keywords
        and len(dec.args) == 2
    ):
        return
    labels, rows = dec.args
    if not isinstance(rows, (ast.List, ast.Tuple)):
        return
    if isinstance(labels, ast.Constant) and isinstance(labels.value, str):
        keys = [s.strip() for s in labels.value.split(",")]
    elif isinstance(labels, (ast.List, ast.Tuple)):
        keys = [
            x.value for x in labels.elts if isinstance(x, ast.Constant) and isinstance(x.value, str)
        ]
        if len(keys) != len(labels.elts):
            return
    else:
        return
    args = {a.arg for a in fn.args.args + fn.args.kwonlyargs}
    if len(keys) != len(set(keys)) or not set(keys) <= args:
        return
    for row in rows.elts[:_MAX_ROWS]:
        fields = (
            [row] if len(keys) == 1 else row.elts if isinstance(row, (ast.List, ast.Tuple)) else []
        )
        if len(fields) == len(keys):
            yield dict(zip(keys, fields, strict=True))


def _value(node: ast.expr, env: dict[str, ast.expr]) -> ast.expr:
    return env.get(node.id, node) if isinstance(node, ast.Name) else node


def _bind_literals(call: ast.Call, env: dict[str, ast.expr]) -> ast.Call | None:
    values = [_value(n, env) for n in call.args]
    kws = [ast.keyword(arg=k.arg, value=_value(k.value, env)) for k in call.keywords]
    if (
        len(values) + len(kws) > 8
        or any(not k.arg for k in kws)
        or len({k.arg for k in kws}) != len(kws)
    ):
        return None
    if not all(_literal(v) for v in [*values, *(k.value for k in kws)]):
        return None
    return ast.Call(func=ast.Name(id="_subject", ctx=ast.Load()), args=values, keywords=kws)


def _expressions(
    subject: _Subject, call: ast.Call, client: ast.expr, env: dict[str, ast.expr]
) -> Iterator[tuple[str, str, str]]:
    base = _bind_literals(call, env)
    if base is None:
        return
    expr = ast.unparse(base)
    if subject.kind == "function":
        args = _bind(subject.function, base)
        if args is None:
            return
        yield "base_function", "", expr
        if (
            base.args
            and isinstance(base.args[0], (ast.List, ast.Tuple))
            and len(base.args[0].elts) >= 2
            and _iterator_allowed(args[0])
        ):
            seq = ast.unparse(base.args[0])
            distinct = len({ast.unparse(n) for n in base.args[0].elts}) > 1
            setup = f"_items = iter({seq})"
            base.args[0] = ast.Name(id="_items", ctx=ast.Load())
            yield "base_remainder", setup, f"({ast.unparse(base)}, list(_items))"
            if distinct:
                yield (
                    "repeat_remainder",
                    f"_items = iter({seq} * 2)",
                    f"({ast.unparse(base)}, list(_items))",
                )
    elif subject.kind == "constructor":
        yield "base_constructor", "", expr
    elif subject.kind == "property":
        yield "base_property", "", expr + "." + subject.function.name
    elif isinstance(client, ast.Call):
        method = _bind_literals(client, env)
        if method is not None:
            method.func = ast.Attribute(value=base, attr=subject.function.name, ctx=ast.Load())
            yield "base_method", "", ast.unparse(method)


def _sites(tree: ast.Module) -> Iterator[tuple[ast.expr, dict[str, ast.expr], dict[str, str]]]:
    top = _imports(tree)
    for node in tree.body:
        for fn in node.body if isinstance(node, ast.ClassDef) else [node]:
            if not isinstance(fn, ast.FunctionDef) or not fn.name.startswith("test"):
                continue
            local = {
                n.id
                for n in ast.walk(fn)
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
            }
            local.update(n.arg for n in ast.walk(fn) if isinstance(n, ast.arg))
            imports = {k: v for k, v in top.items() if k not in local}
            for env in _rows(fn):
                for stmt in fn.body:
                    if not isinstance(stmt, (ast.Assign, ast.Assert, ast.Expr)):
                        break
                    item = stmt.test if isinstance(stmt, ast.Assert) else stmt.value
                    if isinstance(item, ast.Compare):
                        item = item.left
                    if (
                        isinstance(item, ast.Call)
                        and isinstance(item.func, ast.Attribute)
                        and isinstance(item.func.value, ast.Name)
                        and item.func.value.id == "self"
                        and item.func.attr.startswith("assert")
                        and item.args
                    ):
                        item = item.args[0]
                    yield item, env, imports
                    saved: ast.expr | None = None
                    if isinstance(stmt, ast.Assign):
                        if isinstance(stmt.value, ast.Call):
                            # Freeze the arguments now. Subsequent writes cannot
                            # supply a formerly unresolved fixture or change it.
                            bound = _bind_literals(stmt.value, env)
                            if bound is not None:
                                bound.func = stmt.value.func
                                saved = bound
                        elif _literal(stmt.value):
                            saved = stmt.value
                    # Only replay direct, straight-line construction. Do not
                    # reuse a receiver through another operation on it.
                    for name in {n.id for n in ast.walk(stmt) if isinstance(n, ast.Name)}:
                        if isinstance(env.get(name), (ast.Call, ast.List)):
                            del env[name]
                    if isinstance(stmt, ast.Assign):
                        if len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
                            break
                        name = stmt.targets[0].id
                        env.pop(name, None)
                        if saved is not None:
                            env[name] = saved


def _proposals(
    tree: ast.Module, subjects: dict[str, list[_Subject]], *, generator_clients: bool = False
) -> Iterator[Usage]:
    for expr, env, imports in _sites(tree):
        if (
            generator_clients
            and isinstance(expr, ast.Call)
            and isinstance(expr.func, ast.Name)
            and expr.func.id in {"list", "tuple"}
            and not expr.keywords
            and len(expr.args) == 1
            and isinstance(expr.args[0], ast.Call)
        ):
            # Extract only the inner qualified call. No client wrapper is executed.
            expr = expr.args[0]
        attr = expr.func if isinstance(expr, ast.Call) else expr
        receivers = [expr] if isinstance(expr, ast.Call) else []
        if isinstance(attr, ast.Attribute):
            obj = _value(attr.value, env)
            if isinstance(obj, ast.Call):
                receivers.append(obj)
        for call in receivers:
            for subject in subjects.get(_qualified(call.func, imports), []):
                if subject.kind in ("function", "constructor"):
                    if call is not expr:
                        continue
                elif (
                    call is expr
                    or not isinstance(attr, ast.Attribute)
                    or attr.attr != subject.function.name
                    or (subject.kind == "method") != isinstance(expr, ast.Call)
                ):
                    continue
                for kind, setup, expression in _expressions(subject, call, expr, env):
                    if len(expression) + len(setup) > 480 or not subject.name.isascii():
                        continue
                    raw = dict(
                        imports=f"from {subject.module} import {subject.name} as _subject",
                        setup=setup,
                        expression=expression,
                    )
                    try:
                        spec = parse_probe(json.dumps(raw))
                    except ProbeRefused:
                        continue
                    if spec.expression == expression:
                        yield Usage(subject.target, kind, spec)


def _exports(module: str, tree: ast.Module, package: ast.Module) -> set[str]:
    """Only direct names, or star exports backed by a literal __all__."""
    leaf = module.rpartition(".")[2]
    names: set[str] = set()
    for statement in package.body:
        if not isinstance(statement, ast.ImportFrom):
            continue
        if (statement.level, statement.module) not in {(0, module), (1, leaf)}:
            continue
        for alias in statement.names:
            if alias.name == "*":
                for node in tree.body:
                    if (
                        isinstance(node, ast.Assign)
                        and len(node.targets) == 1
                        and isinstance(node.targets[0], ast.Name)
                        and node.targets[0].id == "__all__"
                        and isinstance(node.value, (ast.List, ast.Tuple))
                    ):
                        names.update(
                            n.value
                            for n in node.value.elts
                            if isinstance(n, ast.Constant) and isinstance(n.value, str)
                        )
            elif not alias.asname or alias.asname == alias.name:
                names.add(alias.name)
    return names


def usage_traces(
    tree: Path, targets: Iterable[Target], *, generator_clients: bool = False
) -> UsagePlan:
    """Plan once in a base snapshot. Rotate across anchors and usage types."""
    root = tree.resolve()
    files = python_files(root)
    clipped = len(files) >= MAX_INDEXED_FILES
    unreadable = 0
    total = 0
    buckets: dict[tuple[Target, str], list[Usage]] = {}
    seen: set[tuple[str, ProbeSpec]] = set()
    subjects: dict[str, list[_Subject]] = {}
    targets_by_file: dict[str, list[Target]] = {}
    for target in sorted(set(targets)):
        if target.symbols and _module(target.path):
            targets_by_file.setdefault(target.path, []).append(target)

    def read(path: Path) -> ast.Module | None:
        nonlocal total, unreadable, clipped
        try:
            if path.resolve() != path or not path.is_file() or path.stat().st_size > _MAX_BYTES:
                unreadable += 1
                return None
            raw = path.read_bytes()
            total += len(raw)
            if total > _MAX_TOTAL:
                clipped = True
                return None
            return ast.parse(raw.decode("utf-8"))
        except (OSError, ValueError, RuntimeError, SyntaxError, RecursionError):
            unreadable += 1
            return None

    for path, anchors in targets_by_file.items():
        source = read(root / path)
        if not source:
            continue
        module = _module(path)
        package = Path(path).with_name("__init__.py")
        parent = module.rpartition(".")[0]
        exports: set[str] = set()
        if parent and package.as_posix() != path and (root / package).is_file():
            init = read(root / package)
            if init:
                exports = _exports(module, source, init)
        for anchor in anchors:
            for subject in _subjects(anchor, module, source):
                subjects.setdefault(f"{module}.{subject.name}", []).append(subject)
                if subject.name in exports:
                    subjects.setdefault(f"{parent}.{subject.name}", []).append(
                        replace(subject, module=parent)
                    )
    if subjects:
        for test in files:
            if total > _MAX_TOTAL or len(seen) >= _MAX_SITES:
                clipped = True
                break
            if not (test.name.startswith("test_") or test.name.endswith("_test.py")):
                continue
            parsed = read(test)
            if not parsed:
                continue
            try:
                for usage in _proposals(parsed, subjects, generator_clients=generator_clients):
                    key = (usage.target.path, usage.spec)
                    if key not in seen:
                        seen.add(key)
                        buckets.setdefault((usage.target, usage.source), []).append(usage)
                        if len(seen) >= _MAX_SITES:
                            clipped = True
                            break
            except (ValueError, RecursionError):
                unreadable += 1
    calls = tuple(
        bucket[i] for i in range(_LIMIT) for _, bucket in sorted(buckets.items()) if i < len(bucket)
    )
    return UsagePlan(calls[:_LIMIT], clipped or len(seen) > _LIMIT, unreadable)
