"""Compare bounded prefixes of a public generator on two forms of an iterable."""

from __future__ import annotations

import ast
from collections.abc import Sequence
from pathlib import Path

from attest.review.client_pairs import Window
from attest.review.iterable_examples import _bind, _sequence
from attest.review.probe import ProbeSpec
from attest.review.relations import CallPair, _body, _module
from attest.review.usage_traces import _bind_literals, usage_traces

_PREFIX = 16


class _GeneratorPair(CallPair):
    def probe(self, arm: int) -> ProbeSpec:
        raw = super().probe(arm)
        # A full rendered prefix can exceed the JUnit failure-message limit.
        # Compare all serialized items, never a truncated or partial marker.
        items = (
            "tuple((type(_value).__name__, str(_value)) for _value in "
            f"_attest_prefix({raw.expression}, {_PREFIX}))"
        )
        return ProbeSpec(
            raw.imports
            + "\nfrom hashlib import sha256 as _attest_checksum"
            + "\nfrom json import dumps as _attest_serialize"
            + "\nfrom itertools import islice as _attest_prefix",
            "",
            f"_attest_checksum(_attest_serialize({items}, ensure_ascii=True)"
            ".encode('ascii')).hexdigest()",
        )


def _yields(node: ast.AST) -> bool:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
        return False
    return isinstance(node, (ast.Yield, ast.YieldFrom)) or any(
        _yields(child) for child in ast.iter_child_nodes(node)
    )


def _iterable(arg: ast.arg) -> bool:
    """An iterator need not implement indexing, length or any container methods."""
    hint = arg.annotation
    if hint is None:
        return arg.arg == "iterable"
    if isinstance(hint, ast.Subscript) and ast.unparse(hint.value) in {
        "typing.Optional",
        "Optional",
    }:
        hint = hint.slice
    elif isinstance(hint, ast.BinOp) and isinstance(hint.op, ast.BitOr):
        if isinstance(hint.right, ast.Constant) and hint.right.value is None:
            hint = hint.left
        elif isinstance(hint.left, ast.Constant) and hint.left.value is None:
            hint = hint.right
    if isinstance(hint, ast.Subscript):
        hint = hint.value
    return ast.unparse(hint) in {"Iterable", "typing.Iterable", "collections.abc.Iterable"}


def supports(window: Window) -> bool:
    try:
        for fn in (window.previous, window.current):
            args = fn.args
            if fn.decorator_list or not any(_yields(n) for n in fn.body):
                return False
            if not any(_iterable(arg) for arg in args.posonlyargs + args.args + args.kwonlyargs):
                return False
        return True
    except (RecursionError, ValueError):
        return False


def _pair(w: Window, expression: str) -> CallPair | None:
    node = ast.parse(expression, mode="eval").body
    if (
        not isinstance(node, ast.Call)
        or not isinstance(node.func, ast.Name)
        or node.func.id != "_subject"
    ):
        return None
    call = _bind_literals(node, {})
    if call is None:
        return None
    old, new = _bind(w.previous, call), _bind(w.current, call)
    if old is None or new is None:
        return None
    name = w.current.name
    left = name + ast.unparse(call).removeprefix("_subject")
    values = call.args + [k.value for k in call.keywords]
    for index, (item, a, b) in enumerate(zip(values, old, new, strict=True)):
        if a.arg != b.arg or not _sequence(item) or not (_iterable(a) and _iterable(b)):
            continue
        wrapper = ast.Call(func=ast.Name(id="iter", ctx=ast.Load()), args=[item], keywords=[])
        if index < len(call.args):
            call.args[index] = wrapper
        else:
            call.keywords[index - len(call.args)].value = wrapper
        right = name + ast.unparse(call).removeprefix("_subject")
        if len(right) > 480:
            return None
        return _GeneratorPair(
            w.target.path,
            _module(w.target.path),
            name,
            "iterator",
            "base_generator",
            (left, right),
            _body(w.previous),
            _body(w.current),
            w.changed,
        )
    return None


def generator_pairs(
    base_tree: Path, windows: Sequence[Window], capacity: int
) -> tuple[list[CallPair], bool, int]:
    """Read one bounded old usage plan. Spend at most one slot on each public function."""
    if capacity <= 0:
        return [], False, 0
    eligible = {w.target: w for w in windows if supports(w)}
    if not eligible:
        return [], False, 0
    plan = usage_traces(base_tree, eligible, generator_clients=True)
    pairs = []
    errors = plan.unreadable
    for example in plan.calls:
        if example.source != "base_function" or example.target not in eligible:
            continue
        try:
            pair = _pair(eligible[example.target], example.spec.expression)
        except (RecursionError, ValueError, SyntaxError):
            errors += 1
            continue
        if pair:
            pairs.append(pair)
            del eligible[example.target]
            if len(pairs) >= capacity:
                break
    return pairs, plan.clipped, errors
