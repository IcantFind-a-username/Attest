"""Boundary-only function calls, prepared without evaluating either source."""

from __future__ import annotations

import ast
from collections.abc import Set
from dataclasses import dataclass

from attest.review.probe import ProbeSpec
from attest.review.relations import _functions, _module


@dataclass(frozen=True)
class Idea:
    name: str
    line: int
    kind: str
    spec: ProbeSpec


_TEXT = {
    "strip",
    "lstrip",
    "rstrip",
    "split",
    "rsplit",
    "splitlines",
    "expandtabs",
    "casefold",
    "lower",
    "upper",
    "startswith",
    "endswith",
    "encode",
    "partition",
    "rpartition",
}
_NESTED = (
    ast.ClassDef,
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.Lambda,
    ast.ListComp,
    ast.GeneratorExp,
    ast.SetComp,
    ast.DictComp,
)


def _scope(fn: ast.FunctionDef) -> list[ast.AST]:
    found: list[ast.AST] = []
    stack = [(n, False) for n in reversed(fn.body)]
    while stack:
        node, visited = stack.pop()
        if isinstance(node, _NESTED):
            continue
        if visited:
            found.append(node)
            continue
        # Read the previous value before recording any reassignment.
        stack.append((node, True))
        stack.extend((n, False) for n in reversed(list(ast.iter_child_nodes(node))))
    return found


def _first(fn: ast.FunctionDef) -> ast.arg | None:
    args = fn.args
    positional = args.posonlyargs + args.args
    if (
        fn.decorator_list
        or not positional
        or len(positional) - len(args.defaults) > 1
        or None in args.kw_defaults
    ):
        return None
    return positional[0]


def _literal(arg: ast.arg, nodes: list[ast.AST]) -> str:
    if arg.annotation:
        ann = arg.annotation
        name = ast.unparse(ann.value if isinstance(ann, ast.Subscript) else ann)
        return {
            "str": "''",
            "bytes": "b''",
            "list": "[]",
            "tuple": "()",
            "typing.List": "[]",
            "typing.Tuple": "()",
        }.get(name, "")
    for node in nodes:
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _TEXT
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == arg.arg
        ):
            return "''"
    return ""


def _derived(node: ast.expr, tracked: set[str]) -> bool:
    if isinstance(node, ast.Name):
        return node.id in tracked
    if isinstance(node, ast.Subscript):
        return isinstance(node.slice, ast.Slice) and _derived(node.value, tracked)
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            if attr in _TEXT | {"replace", "decode"}:
                return _derived(node.func.value, tracked)
            if attr in {"fill", "wrap", "join"} and node.args:
                return _derived(node.args[0], tracked)
        if (
            isinstance(node.func, ast.Name)
            and node.func.id in {"list", "tuple", "sorted", "str"}
            and len(node.args) == 1
        ):
            return _derived(node.args[0], tracked)
    return False


def _edge(node: ast.Subscript, added: Set[int], tracked: set[str]) -> bool:
    index = node.slice
    return (
        isinstance(node.ctx, ast.Load)
        and node.lineno in added
        and (isinstance(index, ast.Constant | ast.UnaryOp) and ast.unparse(index) in {"0", "-1"})
        and _derived(node.value, tracked)
    )


def _link(
    nodes: list[ast.AST], param: str, added: Set[int], helpers: set[str]
) -> tuple[int, str] | None:
    # This is a proposal, never a proof of flow or reachability. Drop names
    # on rebinding. Only direct local calls with one positional dependency.
    tracked = {param}
    for node in nodes:
        if isinstance(node, ast.Assign):
            derived = _derived(node.value, tracked)
            for target in node.targets:
                if isinstance(target, ast.Name):
                    if derived:
                        tracked.add(target.id)
                    else:
                        tracked.discard(target.id)
        if isinstance(node, ast.Subscript) and _edge(node, added, tracked):
            return node.lineno, "direct"
        if (
            isinstance(node, ast.Call)
            and node.lineno in added
            and isinstance(node.func, ast.Name)
            and node.func.id in helpers
            and node.args
            and _derived(node.args[0], tracked)
        ):
            return node.lineno, "helper"
    return None


def suggest(path: str, base: str, head: str, added: Set[int]) -> tuple[Idea, ...]:
    module = _module(path)
    if not module or not added:
        return ()
    try:
        old, new = _functions(base), _functions(head)
        scope = {name: _scope(fn) for name, fn in new.items() if not fn.decorator_list}
        helpers = set()
        for name, nodes in scope.items():
            fn = new[name]
            positional = fn.args.posonlyargs + fn.args.args
            if positional and _link(nodes, positional[0].arg, added, set()):
                helpers.add(name)
        results = []
        for name, nodes in scope.items():
            if name not in old:
                continue
            before, after = _first(old[name]), _first(new[name])
            if not before or not after or before.arg != after.arg:
                continue
            target = _link(nodes, after.arg, added, helpers - {name})
            if target is None:
                continue
            previous = _scope(old[name])
            if any(isinstance(n, ast.Yield | ast.YieldFrom) for n in previous + nodes):
                continue
            literal = _literal(before, previous)
            if not literal:
                continue
            line, kind = target
            spec = ProbeSpec(f"from {module} import {name} as _subject", "", f"_subject({literal})")
            results.append(Idea(name, line, kind, spec))
        return tuple(results)
    except (RecursionError, ValueError, SyntaxError):
        return ()
