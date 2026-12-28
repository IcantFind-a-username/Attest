"""Compare an old positional client to its original keyword spelling, privately."""

from __future__ import annotations

import ast
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from attest.review.client_pairs import Window
from attest.review.index import MAX_INDEXED_FILES, python_files
from attest.review.iterable_examples import _bind
from attest.review.probe import ProbeSpec
from attest.review.relations import CallPair, _body, _module
from attest.review.usage_traces import (
    _MAX_BYTES,
    _MAX_TOTAL,
    _bind_literals,
    _exports,
    _imports,
    _qualified,
)


@dataclass(frozen=True)
class _PositionPair(CallPair):
    wrapper: str

    def probe(self, arm: int) -> ProbeSpec:
        raw = super().probe(arm)
        if not self.wrapper:
            return raw
        return ProbeSpec(raw.imports, "", f"{self.wrapper}({raw.expression})")


def _moved(w: Window) -> set[int]:
    """Only named slots common to both signatures can give us a control."""
    old, new = w.previous.args, w.current.args
    if old.vararg or new.vararg or old.kwarg or new.kwarg:
        return set()
    before = [a.arg for a in old.posonlyargs + old.args]
    after = [a.arg for a in new.posonlyargs + new.args]
    n = len(old.posonlyargs)
    if n != len(new.posonlyargs) or before[:n] != after[:n]:
        return set()
    available = set(after[n:])
    return {
        i
        for i in range(n, min(len(before), len(after)))
        if before[i] in available and before[i] != after[i]
    }


def _pair(w: Window, client: ast.Call, wrapper: str) -> CallPair | None:
    original = _bind_literals(client, {})
    if original is None or not any(index < len(original.args) for index in _moved(w)):
        return None
    old = w.previous.args
    required = len(old.posonlyargs)
    named = [
        ast.keyword(arg=a.arg, value=v)
        for a, v in zip(old.args, original.args[required:], strict=False)
    ]
    by_name = ast.Call(
        func=original.func, args=original.args[:required], keywords=named + original.keywords
    )
    if any(
        _bind(fn, call) is None for fn in (w.previous, w.current) for call in (original, by_name)
    ):
        return None
    name = w.previous.name

    def render(call: ast.Call) -> str:
        return name + ast.unparse(call).removeprefix("_subject")

    left, right = render(original), render(by_name)
    if max(len(left), len(right)) > 480:
        return None
    return _PositionPair(
        w.target.path,
        _module(w.target.path),
        name,
        "arguments",
        "base_position",
        (left, right),
        _body(w.previous),
        _body(w.current),
        w.changed,
        wrapper,
    )


def _cases(tree: ast.Module) -> Iterator[tuple[str, ast.Call, str]]:
    imports = _imports(tree)
    for top in tree.body:
        for fn in top.body if isinstance(top, ast.ClassDef) else [top]:
            if not isinstance(fn, ast.FunctionDef) or not fn.name.startswith("test"):
                continue
            local = dict(imports)
            parents: dict[ast.AST, ast.AST] = {}
            for node in ast.walk(fn):
                if isinstance(node, ast.arg):
                    local.pop(node.arg, None)
                elif isinstance(node, ast.alias):
                    local.pop(node.asname or node.name.split(".")[0], None)
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    local.pop(node.name, None)
                elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                    local.pop(node.id, None)
                for child in ast.iter_child_nodes(node):
                    parents[child] = node
            if not local:
                continue
            for stmt in fn.body:
                for call in ast.walk(stmt):
                    if not isinstance(call, ast.Call):
                        continue
                    outer = parents.get(call)
                    wrapper = ""
                    if (
                        isinstance(outer, ast.Call)
                        and isinstance(outer.func, ast.Name)
                        and outer.func.id in {"list", "tuple"}
                        and outer.args == [call]
                        and not outer.keywords
                    ):
                        wrapper = outer.func.id
                    yield _qualified(call.func, local), call, wrapper


def position_pairs(
    root: Path, windows: Sequence[Window], limit: int
) -> tuple[list[CallPair], bool, int]:
    """No project imports, no test bodies or assertions copied, no dynamic arguments."""
    affected = [w for w in windows if _moved(w)]
    if not affected or limit <= 0:
        return [], False, 0
    seen: set[tuple[str, str]] = set()
    sources: dict[Path, ast.Module | None] = {}
    size = unreadable = 0
    clipped = False

    def read(path: Path) -> ast.Module | None:
        nonlocal size, unreadable, clipped
        if path in sources:
            return sources[path]
        sources[path] = None
        try:
            if (
                not path.is_relative_to(root)
                or path.resolve() != path
                or not path.is_file()
                or path.stat().st_size > _MAX_BYTES
            ):
                unreadable += 1
                return None
            raw = path.read_bytes()
            size += len(raw)
            if size > _MAX_TOTAL:
                clipped = True
                return None
            sources[path] = ast.parse(raw.decode("utf-8"))
        except (SyntaxError, ValueError, OSError, RuntimeError, RecursionError):
            unreadable += 1
        return sources[path]

    imports: dict[str, Window] = {}
    for w in affected:
        module = _module(w.target.path)
        name = w.previous.name
        if not module:
            continue
        imports[module + "." + name] = w
        file = root / w.target.path
        init = file.with_name("__init__.py")
        package = module.rpartition(".")[0]
        if package and init != file and init.is_file():
            original, export = read(file), read(init)
            if original and export and name in _exports(module, original, export):
                imports[package + "." + name] = w
    files = python_files(root)
    result: list[CallPair] = []
    for test in files:
        if size > _MAX_TOTAL:
            break
        if not (test.name.startswith("test_") or test.name.endswith("_test.py")):
            continue
        module_tree = read(test)
        sources.pop(test, None)
        if not module_tree:
            continue
        try:
            for symbol, call, wrapper in _cases(module_tree):
                target = imports.get(symbol)
                if target is None:
                    continue
                key = (target.target.path, target.previous.name)
                if key in seen:
                    continue
                candidate = _pair(target, call, wrapper)
                if candidate is None:
                    continue
                if len(result) >= limit:
                    return result, True, unreadable
                seen.add(key)
                result.append(candidate)
        except (RecursionError, ValueError):
            unreadable += 1
    return result, clipped or len(files) >= MAX_INDEXED_FILES, unreadable
