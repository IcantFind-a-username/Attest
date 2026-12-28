"""Public keyword, default and argument-order compatibility, offline R-01."""

from __future__ import annotations

import ast
import json
from collections import defaultdict

from client_slices import _finite

from attest.review import usage_traces as usage
from attest.review.iterable_examples import _examples
from attest.review.probe import ProbeRefused, parse_probe


def predicate(expr):
    if not isinstance(expr, ast.Lambda) or not isinstance(expr.body, ast.Compare):
        return False
    args = expr.args
    body = expr.body
    return (
        len(args.args) == 1
        and not (args.vararg or args.kwarg or args.kwonlyargs or args.posonlyargs or args.defaults)
        and isinstance(body.left, ast.Name)
        and body.left.id == args.args[0].arg
        and len(body.ops) == 1
        and isinstance(body.ops[0], (ast.Lt, ast.Gt, ast.LtE, ast.GtE, ast.Eq, ast.NotEq))
        and len(body.comparators) == 1
        and isinstance(body.comparators[0], ast.Constant)
        and usage._literal(body.comparators[0])
    )


def defaults(fn):
    args = fn.args
    pos = args.posonlyargs + args.args
    pairs = list(zip(reversed(pos), reversed(args.defaults), strict=False))
    pairs += list(zip(args.kwonlyargs, args.kw_defaults, strict=True))
    return {a.arg: ast.dump(v) for a, v in pairs if v is not None}


def fingerprint(fn):
    a = fn.args
    return (
        [x.arg for x in a.posonlyargs],
        [x.arg for x in a.args],
        sorted(x.arg for x in a.kwonlyargs),
        defaults(fn),
        bool(a.vararg),
        bool(a.kwarg),
    )


def reason(old, new, call):
    before = usage._bind(old, call)
    if before is None:
        return None
    after = usage._bind(new, call)
    if after is None:
        # Unknown names can still bind via **kwargs. Defer these.
        if new.args.kwarg and call.keywords:
            return None
        return "rejected"
    count = len(call.args)
    positions = {a.arg: i for i, a in enumerate(new.args.posonlyargs + new.args.args)}
    if any(a.arg in positions and positions[a.arg] != i for i, a in enumerate(before[:count])):
        return "position"
    base, head = defaults(old), defaults(new)
    supplied = {a.arg for a in before}
    if any(base[k] != head[k] for k in base.keys() & head.keys() - supplied):
        return "default"
    return None


def affected(previous, current, call):
    if len(call.args) + len(call.keywords) > 8 or any(not k.arg for k in call.keywords):
        return
    if not all(_finite(a) or predicate(a) for a in [*call.args, *(k.value for k in call.keywords)]):
        return
    if usage._bind(previous, call) is None:
        return
    fn = ast.Name(id="_subject", ctx=ast.Load())
    original = ast.Call(func=fn, args=call.args, keywords=call.keywords)
    changed = reason(previous, current, original)
    if changed:
        yield "original", changed, ast.unparse(original)
        return
    posonly = len(previous.args.posonlyargs)
    replace = call.args[posonly:]
    if not replace or len(replace) > len(previous.args.args):
        return
    keywords = [
        ast.keyword(arg=a.arg, value=v) for a, v in zip(previous.args.args, replace, strict=False)
    ]
    rewrite = ast.Call(func=fn, args=call.args[:posonly], keywords=keywords + call.keywords)
    changed = reason(previous, current, rewrite)
    if changed:
        yield "keyword", changed, ast.unparse(rewrite)


def find(tree, drifts):
    subjects = defaultdict(list)
    recipes = defaultdict(list)
    seen = set()
    errors = size = 0
    clipped = False

    def extract(target, fn, head, module, call, kind):
        for source, why, expr in affected(fn, head, call):
            if len(expr) > 480 or not fn.name.isascii():
                continue
            payload = dict(
                imports=f"from {module} import {fn.name} as _subject", setup="", expression=expr
            )
            try:
                spec = parse_probe(json.dumps(payload))
            except ProbeRefused:
                continue
            if spec.expression != expr or spec in seen:
                continue
            seen.add(spec)
            recipes[target].append((source, kind, why, spec))

    for t, old, new in drifts:
        module = usage._module(t.path)
        if not module:
            continue
        subjects[module + "." + old.name].append((t, old, new, module))
        for _, call in _examples(old):
            extract(t, old, new, module, call, "doc")
        init = (tree / t.path).with_name("__init__.py")
        parent = module.rpartition(".")[0]
        if parent and init != tree / t.path and init.is_file() and init.resolve() == init:
            try:
                if init.stat().st_size > usage._MAX_BYTES:
                    errors += 1
                    continue
                exports = usage._exports(
                    module, ast.parse((tree / t.path).read_text()), ast.parse(init.read_text())
                )
                if old.name in exports:
                    subjects[parent + "." + old.name].append((t, old, new, parent))
            except (OSError, ValueError, SyntaxError, RecursionError):
                errors += 1
    files = usage.python_files(tree)
    for file in files:
        if not (file.name.startswith("test_") or file.name.endswith("_test.py")):
            continue
        if len(seen) >= usage._MAX_SITES:
            clipped = True
            break
        try:
            if file.resolve() != file or file.stat().st_size > usage._MAX_BYTES:
                errors += 1
                continue
            size += file.stat().st_size
            if size > usage._MAX_TOTAL:
                clipped = True
                break
            body = ast.parse(file.read_text())
            bindings = usage._imports(body)
            for node in ast.walk(body):
                if not isinstance(node, ast.Call):
                    continue
                for t, old, new, module in subjects.get(usage._qualified(node.func, bindings), ()):
                    extract(t, old, new, module, node, "test")
        except (ValueError, OSError, SyntaxError, RecursionError):
            errors += 1
    for values in recipes.values():
        values.sort(key=lambda v: v[0] != "original")
    calls = [(t, *v[i]) for i in range(2) for t, v in sorted(recipes.items()) if len(v) > i]
    return calls[:2], clipped or len(seen) > 2 or len(files) >= usage.MAX_INDEXED_FILES, errors
