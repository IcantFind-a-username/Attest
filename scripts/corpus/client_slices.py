"""Extract bounded old inputs independent of expected answers. Offline R-01 only."""

from __future__ import annotations

import ast
import json
from collections import defaultdict
from dataclasses import replace
from pathlib import Path

from attest.review import usage_traces as u
from attest.review.probe import ProbeRefused, parse_probe

OBSERVERS = {"list", "tuple", "sorted", "len", "sum", "any", "all"}
LIMIT = 32


def _finite(expr):
    if u._literal(expr):
        return True
    if not isinstance(expr, ast.Call) or not isinstance(expr.func, ast.Name) or expr.keywords:
        return False
    if expr.func.id in ("iter", "list", "tuple"):
        return (
            len(expr.args) == 1
            and isinstance(expr.args[0], (ast.List, ast.Tuple))
            and u._literal(expr.args[0])
        )
    if expr.func.id != "range" or not 1 <= len(expr.args) <= 3:
        return False
    if not all(
        isinstance(x, ast.Constant) and type(x.value) is int and 0 <= x.value <= 64
        for x in expr.args
    ):
        return False
    return len(expr.args) != 3 or expr.args[-1].value > 0


def _closed(call):
    return (
        len(call.args) + len(call.keywords) <= 8
        and all(_finite(v) for v in call.args)
        and all(k.arg and _finite(k.value) for k in call.keywords)
        and len({k.arg for k in call.keywords}) == len(call.keywords)
    )


def _observer(call, parents):
    outer = parents.get(call)
    if (
        isinstance(outer, ast.Call)
        and isinstance(outer.func, ast.Name)
        and outer.func.id in OBSERVERS
        and not outer.keywords
        and outer.args == [call]
    ):
        return outer.func.id
    return ""


def _forms(subject, call, receiver):
    name = ast.Name(id="_subject", ctx=ast.Load())
    if subject.kind == "function":
        fn = subject.function
        target = name
    elif subject.kind == "method" and receiver is not None and _closed(receiver):
        fn = subject.function
        args = fn.args
        if not (args.posonlyargs or args.args):
            return
        params = ast.arguments(
            posonlyargs=args.posonlyargs[1:],
            args=args.args if args.posonlyargs else args.args[1:],
            vararg=args.vararg,
            kwonlyargs=args.kwonlyargs,
            kw_defaults=args.kw_defaults,
            kwarg=args.kwarg,
            defaults=args.defaults,
        )
        fn = ast.FunctionDef(name=fn.name, args=params, body=[], decorator_list=[])
        target = ast.Attribute(
            value=ast.Call(func=name, args=receiver.args, keywords=receiver.keywords),
            attr=fn.name,
            ctx=ast.Load(),
        )
    else:
        return
    if not _closed(call) or u._bind(fn, call) is None:
        return
    yield "closed", ast.Call(func=target, args=call.args, keywords=call.keywords)
    posonly = len(fn.args.posonlyargs)
    editable = call.args[posonly:]
    if editable and len(editable) <= len(fn.args.args):
        kwargs = [
            ast.keyword(arg=a.arg, value=v) for a, v in zip(fn.args.args, editable, strict=False)
        ]
        yield (
            "keyword",
            ast.Call(func=target, args=call.args[:posonly], keywords=kwargs + call.keywords),
        )


def _extract(tree, subjects, imports, basis):
    parents = {kid: parent for parent in ast.walk(tree) for kid in ast.iter_child_nodes(parent)}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        receiver = None
        dest = node.func
        if isinstance(dest, ast.Attribute) and isinstance(dest.value, ast.Call):
            receiver = dest.value
            dest = receiver.func
        key = u._qualified(dest, imports)
        for subject in subjects.get(key, ()):
            if receiver is not None:
                if subject.kind != "method" or node.func.attr != subject.function.name:
                    continue
            elif subject.kind != "function":
                continue
            obs = _observer(node, parents)
            for kind, expr in _forms(subject, node, receiver):
                out = ast.unparse(expr)
                if obs:
                    if kind == "closed":
                        kind = "observer"
                    out = f"{obs}({out})"
                if len(out) > 480 or not subject.name.isascii():
                    continue
                data = dict(
                    imports=f"from {subject.module} import {subject.name} as _subject",
                    setup="",
                    expression=out,
                )
                try:
                    spec = parse_probe(json.dumps(data))
                except ProbeRefused:
                    continue
                if spec.expression == out:
                    yield u.Usage(subject.target, basis + "_" + kind, spec)


def _documented(subject):
    if subject.kind != "function":
        return
    key = subject.module + "." + subject.name
    text = ast.get_docstring(subject.function, clean=False) or ""
    count = 0
    for line in text[:8192].splitlines():
        line = line.strip()
        if not line.startswith(">>> ") or "#" in line or len(line) > 480:
            continue
        count += 1
        if count > 8:
            break
        try:
            tree = ast.parse(line[4:].strip(), mode="eval")
        except (SyntaxError, ValueError, RecursionError):
            continue
        yield from _extract(tree, {key: [subject]}, {subject.name: key}, "doc")


def _from_tests(tree, subjects):
    bindings = u._imports(tree)
    for fn in tree.body:
        for test in fn.body if isinstance(fn, ast.ClassDef) else [fn]:
            if not isinstance(test, ast.FunctionDef) or not test.name.startswith("test"):
                continue
            imports = dict(bindings)
            for node in ast.walk(test):
                if isinstance(node, ast.arg):
                    imports.pop(node.arg, None)
                if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                    imports.pop(node.id, None)
                if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    imports.pop(node.name, None)
                if isinstance(node, ast.alias):
                    imports.pop(node.asname or node.name.split(".")[0], None)
            for stmt in test.body:
                yield from _extract(stmt, subjects, imports, "test")


def discover(root: Path, targets) -> u.UsagePlan:
    subjects = defaultdict(list)
    buckets = defaultdict(list)
    seen = set()
    cache = {}
    errors = total = 0
    clipped = False

    def read(path):
        nonlocal errors, total, clipped
        if path in cache:
            return cache[path]
        cache[path] = None
        try:
            if path.resolve() != path or not path.is_file() or path.stat().st_size > u._MAX_BYTES:
                errors += 1
                return None
            if total + path.stat().st_size > u._MAX_TOTAL:
                clipped = True
                return None
            data = path.read_bytes()
            total += len(data)
            cache[path] = ast.parse(data.decode("utf-8"))
        except (SyntaxError, ValueError, RecursionError, OSError, RuntimeError):
            errors += 1
        return cache[path]

    def add(items):
        nonlocal errors, clipped
        try:
            for item in items:
                if len(seen) >= u._MAX_SITES:
                    clipped = True
                    break
                key = item.target.path, item.spec
                if key not in seen:
                    seen.add(key)
                    buckets[item.target, item.source].append(item)
        except (ValueError, RecursionError):
            errors += 1

    for t in sorted(set(targets)):
        module = u._module(t.path)
        if not t.symbols or not module:
            continue
        tree = read(root / t.path)
        if tree is None:
            continue
        parent = module.rpartition(".")[0]
        init = (root / t.path).with_name("__init__.py")
        exports = set()
        if parent and init != root / t.path and init.is_file():
            package = read(init)
            if package:
                exports = u._exports(module, tree, package)
        for subject in u._subjects(t, module, tree):
            if subject.kind not in {"method", "function"}:
                continue
            subjects[module + "." + subject.name].append(subject)
            if subject.name in exports:
                subjects[parent + "." + subject.name].append(replace(subject, module=parent))
            add(_documented(subject))
    if subjects:
        files = u.python_files(root)
        clipped |= len(files) >= u.MAX_INDEXED_FILES
        for test in files:
            if len(seen) >= u._MAX_SITES:
                clipped = True
                break
            if not (test.name.startswith("test_") or test.name.endswith("_test.py")):
                continue
            tree = read(test)
            if tree:
                add(_from_tests(tree, subjects))
    calls = tuple(
        bucket[i] for i in range(LIMIT) for _, bucket in sorted(buckets.items()) if i < len(bucket)
    )
    return u.UsagePlan(calls[:LIMIT], clipped or len(calls) > LIMIT, errors)
