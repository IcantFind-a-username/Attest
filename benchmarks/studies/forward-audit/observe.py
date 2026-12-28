"""Pytest observer for scoring only. Mount into a disposable, networkless test container."""

import json
import sys
from pathlib import Path

import pytest

rows: dict[str, dict] = {}


def pytest_runtest_logreport(report):
    result = rows.setdefault(report.nodeid, {})
    if report.when in result or hasattr(report, "wasxfail"):
        result["invalid"] = True
    result[report.when] = report.outcome
    if report.failed and report.when == "call":
        error = getattr(report.longrepr, "reprcrash", None)
        if error:
            result["failure"] = str(error.message)[:300]


if __name__ == "__main__":
    module = sys.argv[1]
    args = ["-p", "no:cacheprovider", "-o", "addopts=", "-q", "--tb=short"]
    if sys.argv[2] == "ignore":
        args.extend(("-W", "ignore"))
    status = pytest.main([*args, *sys.argv[3:]], plugins=[sys.modules[__name__]])
    origin = getattr(sys.modules.get(module), "__file__", None)
    local = bool(origin and Path(origin).resolve().is_relative_to("/attest/tree"))
    print("\nUPSTREAM_ROWS " + json.dumps({"rows": rows, "local": local}), flush=True)
    raise SystemExit(status)
