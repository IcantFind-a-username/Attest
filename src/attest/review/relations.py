"""Propose pairs of calls from changed, existing Python functions.

The annotation only licenses an experiment. Even agreement on the base revision
does not imply that the author promised the two representations are equivalent.
Base examples are parsed through a bounded grammar. Discovery never executes the tree.
"""

from __future__ import annotations

import ast
import keyword
from bisect import bisect_left
from collections.abc import Iterator, Set
from dataclasses import dataclass

from attest.review.iterable_examples import iterator_example
from attest.review.probe import ProbeSpec

# One deterministic representative per family. Do not search for a more
# favourable pair after seeing a result.
_FAMILIES = (
    ("number", "int", "float", "1", "1.0"),
    ("sequence", "list", "tuple", "[1, 2]", "(1, 2)"),
    ("sequence", "list[str]", "tuple[str]", "['a', 'b']", "('a', 'b')"),
    ("buffer", "bytes", "bytearray", "b'a'", "bytearray(b'a')"),
)


_TEXT_OPERATIONS = {
    "strip": ("a", " a "),
    "lstrip": ("a", " a"),
    "rstrip": ("a", "a "),
    "lower": ("a", "A"),
    "upper": ("a", "A"),
    "casefold": ("a", "A"),
    "splitlines": ("a", "a\n"),
}


@dataclass(frozen=True)
class CallPair:
    path: str
    module: str
    symbol: str
    family: str
    basis: str
    calls: tuple[str, str]
    base_body: range
    head_body: range
    changed: tuple[int, ...]

    def probe(self, arm: int) -> ProbeSpec:
        # The function may itself be named repr, json or another recorder dependency.
        return ProbeSpec(
            f"from {self.module} import {self.symbol} as _attest_subject",
            "",
            "_attest_subject" + self.calls[arm].removeprefix(self.symbol),
        )


def _module(path: str) -> str:
    if not path.endswith(".py") or path.endswith("_test.py"):
        return ""
    parts = path[:-3].split("/")
    if any(
        not part.isascii()
        or not part.isidentifier()
        or keyword.iskeyword(part)
        or part in {"tests", "test", "build", "dist", "venv", "node_modules"}
        or part.startswith("test_")
        for part in parts
    ):
        return ""
    if len(parts) > 1 and parts[0] in {"src", "lib"}:
        parts.pop(0)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _representations(annotation: ast.expr) -> set[str]:
    if isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
        return _representations(annotation.left) | _representations(annotation.right)
    if isinstance(annotation, ast.Subscript):
        if ast.unparse(annotation.value) in {"Union", "typing.Union"} and isinstance(
            annotation.slice, ast.Tuple
        ):
            return set().union(*(_representations(item) for item in annotation.slice.elts))
        origin = (
            ast.unparse(annotation.value).removeprefix("typing.").removeprefix("collections.abc.")
        )
        if origin in {"Iterable", "Sequence"}:
            element = ast.unparse(annotation.slice)
            if element == "int":
                return {"list", "tuple"}
            if element == "str":
                return {"list[str]", "tuple[str]"}
        return {
            "list[str]": {"list[str]"},
            "tuple[str, ...]": {"tuple[str]"},
            "tuple[str, str]": {"tuple[str]"},
            "list[int]": {"list"},
            "tuple[int, ...]": {"tuple"},
            "tuple[int, int]": {"tuple"},
        }.get(ast.unparse(annotation), set())
    if isinstance(annotation, ast.Name):
        # PEP 484 accepts an int argument at a float parameter.
        return {"int", "float"} if annotation.id == "float" else {annotation.id}
    return set()


def _parameter(function: ast.FunctionDef) -> tuple[str, set[str]] | None:
    args = function.args
    positional = args.posonlyargs + args.args
    if (
        function.decorator_list
        or not positional
        or len(positional) - len(args.defaults) > 1
        or None in args.kw_defaults
        or any(isinstance(node, ast.Yield | ast.YieldFrom) for node in ast.walk(function))
    ):
        return None
    annotation = positional[0].annotation
    try:
        if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
            annotation = ast.parse(annotation.value, mode="eval").body
        types = _representations(annotation) if annotation is not None else {"untyped"}
        return positional[0].arg, types
    except (SyntaxError, ValueError, RecursionError):
        return None


def _calls(node: ast.AST) -> Iterator[ast.Call]:
    if isinstance(
        node,
        ast.FunctionDef
        | ast.AsyncFunctionDef
        | ast.ClassDef
        | ast.Lambda
        | ast.ListComp
        | ast.DictComp
        | ast.SetComp
        | ast.GeneratorExp,
    ):
        return
    if isinstance(node, ast.Call):
        yield node
    for child in ast.iter_child_nodes(node):
        yield from _calls(child)


def _suggestion(
    previous: ast.FunctionDef, current: ast.FunctionDef
) -> tuple[str, str, str, str] | None:
    before, after = _parameter(previous), _parameter(current)
    if before is None or after is None:
        return None
    arg, old_types = before
    _, new_types = after
    for family, left, right, first, second in _FAMILIES:
        if {left, right} <= old_types & new_types:
            return family, "annotation", first, second

    # The head cannot suggest a normalization. Its removal is itself a
    # reason to try both representations from the old operation.
    text = {"str", "untyped"}
    for statement in previous.body:
        for call in _calls(statement):
            func = call.func
            if call.keywords:
                continue
            if (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id == arg
                and not call.args
                and func.attr in _TEXT_OPERATIONS
                and text & old_types
                and text & new_types
            ):
                a, b = _TEXT_OPERATIONS[func.attr]
                return func.attr, "base_operation", repr(a), repr(b)
            if (
                isinstance(func, ast.Name)
                and old_types == new_types == {"untyped"}
                and len(call.args) == 1
                and isinstance(call.args[0], ast.Name)
                and call.args[0].id == arg
            ):
                for family, left, right, first, second in _FAMILIES:
                    if func.id in (left, right):
                        return family, "base_operation", first, second
    return None


def _functions(source: str) -> dict[str, ast.FunctionDef]:
    module = ast.parse(source)
    functions: dict[str, ast.FunctionDef] = {}
    blocked: set[str] = set()
    for node in module.body:
        if isinstance(node, ast.FunctionDef):
            if node.name in functions:
                blocked.add(node.name)
            functions[node.name] = node
        elif isinstance(node, ast.AsyncFunctionDef | ast.ClassDef):
            blocked.add(node.name)
        else:
            for item in ast.walk(node):
                if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store | ast.Del):
                    blocked.add(item.id)
                if isinstance(item, ast.alias):
                    blocked.add(item.asname or item.name.split(".")[0])
    return {
        name: func
        for name, func in functions.items()
        if name not in blocked and name.isascii() and not name.startswith("_")
    }


def _body(function: ast.FunctionDef) -> range:
    return range(function.body[0].lineno, (function.end_lineno or function.lineno) + 1)


def pairs_for_change(
    path: str,
    base: str,
    head: str,
    added: Set[int],
) -> tuple[CallPair, ...]:
    """Only calls possible under both signatures, in source order."""
    module = _module(path)
    if not module or not added:
        return ()
    pairs = []
    examples = []
    lines = sorted(added)
    try:
        old = _functions(base)
        for name, current in _functions(head).items():
            previous = old.get(name)
            body = _body(current)
            changed = tuple(lines[bisect_left(lines, body.start) : bisect_left(lines, body.stop)])
            if not previous or not changed:
                continue
            suggestion = _suggestion(previous, current)
            if suggestion:
                family, basis, first, second = suggestion
                pairs.append(
                    CallPair(
                        path,
                        module,
                        name,
                        family,
                        basis,
                        (f"{name}({first})", f"{name}({second})"),
                        _body(previous),
                        body,
                        changed,
                    )
                )
            example = iterator_example(previous, current)
            if example:
                basis, first, second = example
                examples.append(
                    CallPair(
                        path,
                        module,
                        name,
                        "iterator",
                        basis,
                        (f"{name}({first})", f"{name}({second})"),
                        _body(previous),
                        body,
                        changed,
                    )
                )
    except (SyntaxError, ValueError, RecursionError):
        return ()
    return tuple(pairs + examples)
