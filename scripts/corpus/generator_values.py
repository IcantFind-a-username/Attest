"""Separate string conversion observations on the complete D-317 development plan."""

from __future__ import annotations

import argparse
import ast
import json
from contextlib import contextmanager
from dataclasses import asdict

import generator_audit as prefix

from attest.review.probe import ProbeSpec, hygiene_refusal, parse_probe

HOME = prefix.HOME.parent / "generator-values"
REGISTERED = "90fed555b5327dd60a9c6a2317df6d2b5b01edde75d74fe6428e6fc0c55977c9"


def render(spec: ProbeSpec) -> ProbeSpec:
    """Measure the public text form. Never scrub, rewrite or normalize the recording."""
    node = ast.parse(spec.expression, mode="eval").body
    if (
        not isinstance(node, ast.Call)
        or not isinstance(node.func, ast.Name)
        or node.func.id != "tuple"
        or node.keywords
    ):
        raise ValueError("wrong wrapper")
    (inner,) = node.args
    if (
        not isinstance(inner, ast.Call)
        or not isinstance(inner.func, ast.Name)
        or inner.func.id != "_attest_prefix"
        or inner.keywords
    ):
        raise ValueError("unbounded consumer")
    call, limit = inner.args
    if (
        not isinstance(limit, ast.Constant)
        or type(limit.value) is not int
        or limit.value != 16
        or spec.setup
    ):
        raise ValueError("changed prefix")
    if (
        not isinstance(call, ast.Call)
        or not isinstance(call.func, ast.Name)
        or call.func.id != "_subject"
    ):
        raise ValueError("different invocation")
    expr = f"tuple((type(_value).__name__, str(_value)) for _value in {ast.unparse(inner)})"
    result = parse_probe(json.dumps(dict(imports=spec.imports, setup="", expression=expr)))
    if result.expression != expr or hygiene_refusal(result):
        raise ValueError("ambiguous value rendering")
    return result


def proposals():
    rows = prefix.records()
    for r in rows:
        for job in r["jobs"]:
            (call,) = job["calls"]
            call.update(spec=asdict(render(ProbeSpec(**call["spec"]))), sources=["generator_text"])
            job.update(unit=job["unit"].replace("prefix-", "text-", 1))
    if sum(len(r["jobs"]) for r in rows) != 15 or len(rows) != 225:
        raise ValueError("changed prefix coverage")
    return rows


@contextmanager
def observation(rows):
    """Use D-317's controller without sharing output or altering the earlier cohort."""
    old = prefix.HOME, prefix.PLAN, prefix.REGISTERED, prefix.assemble
    try:
        prefix.HOME, prefix.PLAN, prefix.REGISTERED = HOME, HOME / "plan.json", REGISTERED
        prefix.assemble = lambda: iter(rows)
        yield
    finally:
        prefix.HOME, prefix.PLAN, prefix.REGISTERED, prefix.assemble = old


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "run", "audit"))
    arg = parser.parse_args().action
    with observation(proposals()):
        if arg == "freeze":
            prefix.freeze()
        else:
            prefix.evaluate(arg)


if __name__ == "__main__":
    main()
