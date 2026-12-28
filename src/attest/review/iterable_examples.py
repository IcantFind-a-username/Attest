"""Bounded examples for comparing reusable and single-pass inputs.

Inspect an old function's own examples, never the expected output. Render
arguments from a small grammar. No project imports, eval or doctest execution.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator

_MAX_ITEMS = 32
_MAX_NUMBER = 1024
_MAX_WIDTH = 256


def _integer(node: ast.expr) -> int | None:
    sign = 1
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        sign, node = -1, node.operand
    if (
        isinstance(node, ast.Constant)
        and type(node.value) is int
        and abs(node.value) <= _MAX_NUMBER
    ):
        return sign * node.value
    return None


def _scalar(node: ast.expr) -> bool:
    if _integer(node) is not None:
        return True
    if not isinstance(node, ast.Constant):
        return False
    value = node.value
    if isinstance(value, str):
        return len(value) <= 12 and value.isascii() and value.isalnum()
    return value is None or type(value) is bool


def _sequence(node: ast.expr) -> bool:
    if isinstance(node, ast.List | ast.Tuple):
        return 0 < len(node.elts) <= _MAX_ITEMS and all(_scalar(x) for x in node.elts)
    if not (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "range"
        and 1 <= len(node.args) <= 3
        and not node.keywords
    ):
        return False
    args: list[int] = []
    for part in node.args:
        n = _integer(part)
        if n is None:
            return False
        args.append(n)
    return (len(args) < 3 or args[2] != 0) and 0 < len(range(*args)) <= _MAX_ITEMS


def _bind(fn: ast.FunctionDef, call: ast.Call) -> list[ast.arg] | None:
    """Match supplied values in call order. Refuse catch-all keyword guesses."""
    args = fn.args
    pos = args.posonlyargs + args.args
    bound = pos[: len(call.args)]
    if len(call.args) > len(pos):
        if args.vararg is None:
            return None
        bound += [args.vararg] * (len(call.args) - len(pos))
    names = {a.arg: a for a in args.args + args.kwonlyargs}
    for kw in call.keywords:
        if not kw.arg or kw.arg not in names or names[kw.arg] in bound:
            return None
        bound.append(names[kw.arg])
    required = pos[: len(pos) - len(args.defaults)] + [
        a for a, default in zip(args.kwonlyargs, args.kw_defaults, strict=True) if default is None
    ]
    return bound if all(a in bound for a in required) else None


def _iterator_allowed(arg: ast.arg) -> bool:
    hint = arg.annotation
    if hint is None:
        return True
    if isinstance(hint, ast.Subscript):
        hint = hint.value
    return ast.unparse(hint) in {"Iterable", "typing.Iterable", "collections.abc.Iterable"}


def _examples(fn: ast.FunctionDef) -> Iterator[tuple[str, ast.Call]]:
    doc = ast.get_docstring(fn, clean=False)
    if not doc:
        return
    count = 0
    for line in doc[:8192].splitlines():
        line = line.strip()
        if not line.startswith(">>> ") or len(line) > _MAX_WIDTH or "#" in line:
            continue
        count += 1
        if count > 8:
            break
        try:
            call = ast.parse(line[4:].strip(), mode="eval").body
        except (ValueError, SyntaxError, RecursionError):
            continue
        if (
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Name)
            and call.func.id == fn.name
            and len(call.args) + len(call.keywords) <= 8
        ):
            yield "base_example", call


def _repetition(fn: ast.FunctionDef) -> Iterator[tuple[str, ast.Call]]:
    """If the base materializes variadic pools then repeats them, try two singleton pools.

    Singletons remove value ambiguity for consumers that select a member of a pool.
    Only the first pool changes representation.
    """
    args = fn.args
    if not args.vararg or args.args or args.posonlyargs:
        return
    multipliers = {
        arg.arg
        for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True)
        if default is not None and _integer(default) == 1
    }
    for stmt in fn.body:
        if not isinstance(stmt, ast.Assign | ast.Return) or stmt.value is None:
            continue
        expr = stmt.value
        if not (
            isinstance(expr, ast.BinOp)
            and isinstance(expr.op, ast.Mult)
            and isinstance(expr.right, ast.Name)
            and expr.right.id in multipliers
        ):
            continue
        pools = expr.left
        if not (_is_call(pools, {"list", "tuple"}, 1) and isinstance(pools, ast.Call)):
            continue
        inner = pools.args[0]
        if (
            isinstance(inner, ast.Call)
            and _is_call(inner, {"map"}, 2)
            and isinstance(inner.args[0], ast.Name)
            and inner.args[0].id in {"list", "tuple"}
            and isinstance(inner.args[1], ast.Name)
            and inner.args[1].id == args.vararg.arg
        ):
            call = ast.Call(
                func=ast.Name(id=fn.name, ctx=ast.Load()),
                args=[ast.List(elts=[ast.Constant(value=n)], ctx=ast.Load()) for n in (1, 2)],
                keywords=[ast.keyword(arg=expr.right.id, value=ast.Constant(value=2))],
            )
            yield "base_repetition", call
            return


def _is_call(node: ast.expr, names: set[str], arity: int) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in names
        and not node.keywords
        and len(node.args) == arity
    )


def iterator_example(
    previous: ast.FunctionDef, current: ast.FunctionDef, *, client: ast.Call | None = None
) -> tuple[str, str, str] | None:
    """Emit at most one pair per public function. No learned value or outcome is an input."""
    for fn in (previous, current):
        if fn.decorator_list or any(isinstance(n, ast.Yield | ast.YieldFrom) for n in ast.walk(fn)):
            return None
    sources = (
        (iter([("base_client", client)]),)
        if client is not None
        else (_repetition(previous), _examples(previous))
    )
    for source in sources:
        for basis, call in source:
            old, new = _bind(previous, call), _bind(current, call)
            values = call.args + [kw.value for kw in call.keywords]
            if old is None or new is None or not all(_scalar(v) or _sequence(v) for v in values):
                continue
            for i, value in enumerate(values):
                if _sequence(value) and _iterator_allowed(old[i]) and _iterator_allowed(new[i]):
                    parts = [ast.unparse(v) for v in values]
                    prefixes = [""] * len(call.args) + [f"{kw.arg}=" for kw in call.keywords]

                    args = [p + s for p, s in zip(prefixes, parts, strict=True)]
                    left = ", ".join(args)
                    args[i] = f"{prefixes[i]}iter({parts[i]})"
                    return basis, left, ", ".join(args)
    return None
