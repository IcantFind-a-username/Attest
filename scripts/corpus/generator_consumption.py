"""Record bounded iteration of a direct call to a known synchronous generator."""

from __future__ import annotations

import ast
import json

from attest.review.probe import ProbeSpec, hygiene_refusal, parse_probe
from attest.review.relations import _module
from attest.review.usage_traces import _exports, _literal


def _yields(node: ast.AST) -> bool:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
        return False
    return isinstance(node, (ast.Yield, ast.YieldFrom)) or any(
        _yields(child) for child in ast.iter_child_nodes(node)
    )


def consume(
    path: str, source: str, spec: ProbeSpec, package: str | None = None
) -> ProbeSpec | None:
    """Keep the exact arguments and any exceptions. Never exhaust an unbounded stream."""
    module = _module(path)
    if not module or spec.setup or spec.literals_hint or len(spec.expression) > 480:
        return None
    try:
        (stmt,) = ast.parse(spec.imports).body
        if not isinstance(stmt, ast.ImportFrom) or stmt.level or not stmt.module:
            return None
        (item,) = stmt.names
        if item.name.startswith("_") or item.asname != "_subject" or not item.name.isascii():
            return None
        tree = ast.parse(source)
        if stmt.module != module and (
            not package
            or stmt.module != module.rpartition(".")[0]
            or item.name not in _exports(module, tree, ast.parse(package))
        ):
            return None
        (fn,) = (
            n
            for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and n.name == item.name
        )
        if (
            not isinstance(fn, ast.FunctionDef)
            or fn.decorator_list
            or not any(_yields(n) for n in fn.body)
        ):
            return None
        call = ast.parse(spec.expression, mode="eval").body
        if (
            not isinstance(call, ast.Call)
            or not isinstance(call.func, ast.Name)
            or call.func.id != "_subject"
        ):
            return None
        if not all(_literal(x) for x in call.args) or not all(
            k.arg and _literal(k.value) for k in call.keywords
        ):
            return None
        expression = f"tuple(_attest_prefix({spec.expression}, 16))"
        proposal = dict(
            imports=spec.imports + "\nfrom itertools import islice as _attest_prefix",
            setup="",
            expression=expression,
        )
        checked = parse_probe(json.dumps(proposal))
        if checked.expression != expression or hygiene_refusal(checked):
            return None
        return checked
    except (ValueError, SyntaxError, RecursionError):
        return None
