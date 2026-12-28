"""Recheck D-135 labels, independently of discovery and certification. Diagnostic only."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from container_pairing import _git  # noqa: E402
from runtime_contract_shadow import archive  # noqa: E402

from attest.execution.container_adapter import image_id  # noqa: E402
from attest.execution.container_images import provision_scm_version_file  # noqa: E402

DATA = ROOT / "benchmarks/attest-v2/runs/2026-09-05-forward-pairs.json"
CORPUS = ROOT / ".attest/corpora/real-forward-20261227"

OBSERVER = ROOT / "benchmarks/studies/forward-audit/observe.py"
MODULES = {"attrs": "attr", "more-itertools": "more_itertools"}
EXPECT = {"base": "passed", "head": "failed", "parent": "failed", "fix": "passed"}


def same_node(trace: dict, node: str) -> bool:
    """Do not combine unrelated errors, tests, missing files or xfails across revisions."""
    for side, expected in EXPECT.items():
        observed = trace.get(side, {})
        result = observed.get("rows", {}).get(node, {})
        if (
            not observed.get("local")
            or observed.get("exit") != (0 if expected == "passed" else 1)
            or result.get("setup") != "passed"
            or result.get("teardown") != "passed"
            or result.get("invalid")
            or result.get("call") != expected
        ):
            return False
    return True


def observe(
    tree: Path, module: str, targets: list[str], image: str, log: Path, warnings: str
) -> dict:
    cmd = [
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "--network=none",
        "--read-only",
        "--user=65534:65534",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=16",
        "--memory=1200m",
        "--cpus=1",
        "--ulimit=cpu=65:65",
        "--tmpfs=/tmp:rw,nosuid,nodev,size=256m",
        "-v",
        f"{tree}:/attest/tree:ro",
        "-v",
        f"{OBSERVER}:/observe.py:ro",
        "-w",
        "/attest/tree",
        "--entrypoint=/usr/bin/env",
        image,
        "-i",
        "HOME=/tmp",
        "TMPDIR=/tmp",
        "PATH=/usr/local/bin:/usr/bin:/bin",
        "PYTHONPATH=/attest/tree/src:/attest/tree",
        "PYTHONDONTWRITEBYTECODE=1",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
        "HYPOTHESIS_STORAGE_DIRECTORY=/tmp/hypothesis",
        "python3",
        "/observe.py",
        module,
        warnings,
        *targets,
    ]
    try:
        run = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90)
    except subprocess.TimeoutExpired:
        return {"exit": -1}
    log.write_bytes(run.stdout)
    reports = re.findall(rb"^UPSTREAM_ROWS (.*)$", run.stdout, re.M)
    data = json.loads(reports[0]) if len(reports) == 1 else {}
    return {**data, "exit": run.returncode}


def verify(item: dict, image: str, output: Path, warnings: str) -> dict:
    name, fix = item["repo"], item["fix"]
    repo = CORPUS / name / "repo"
    if repo.resolve() != repo or not re.fullmatch(r"[a-z0-9-]+", name):
        raise ValueError("invalid repository")
    revs = {key: item[key] for key in ("base", "head", "fix")}
    if not all(re.fullmatch("[0-9a-f]{40}", rev) for rev in revs.values()):
        raise ValueError("invalid revision")
    revs["parent"] = _git(repo, "rev-parse", fix + "^").strip()
    tests = item["test_files"]
    if not all(re.fullmatch(r"[A-Za-z0-9_/-]+\.py", t) and not t.startswith("/") for t in tests):
        raise ValueError("invalid test path")
    files = {
        t: subprocess.check_output(["git", "-C", str(repo), "show", f"{fix}:{t}"]) for t in tests
    }
    # D-135 records the selected node names, but keeps the whole list of changed files.
    # Recover the containing file structurally, never by trying tests to see which fail.
    required = {n.split("[", 1)[0].split("::")[-1] for n in item["nodes"]}
    if len(files) == 1:
        (path,) = files
    else:
        (path,) = [
            t for t, code in files.items() if all(f"def {n}(".encode() in code for n in required)
        ]
    targets = [f"{path}::{n}" for n in item["nodes"]]
    trace = {}
    for side, rev in revs.items():
        with tempfile.TemporaryDirectory() as directory:
            tree = Path(directory).resolve() / "source"
            archive(repo, rev, tree)
            for filename, code in files.items():
                target = tree / filename
                if target.resolve() != target or target.is_symlink():
                    raise ValueError("indirect test file")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(code)
            provision_scm_version_file(tree)
            trace[side] = observe(
                tree,
                MODULES.get(name, name),
                targets,
                image,
                output / f"{fix}-{side}.log",
                warnings,
            )
    matches = [node for node in targets if same_node(trace, node)]
    print(name, item["head"][:10], fix[:10], len(matches), len(targets), flush=True)
    return {"library": name, **revs, "targets": targets, "matches": matches, "trace": trace}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("warnings", choices=("project", "ignore"))
    parser.add_argument("--repeat", type=int, choices=(1, 2, 3), default=1)
    args = parser.parse_args()
    warnings = args.warnings
    output = CORPUS / ("oracles" if warnings == "ignore" else "oracles-project")
    if args.repeat > 1:
        if warnings != "project":
            parser.error("additional checks use the project policy")
        output = CORPUS / f"oracles-project-{args.repeat}"
    rows = [r for r in json.loads(DATA.read_text())["pairs"] if r["resolved"]]
    image = image_id("attest-base-observe:1")
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise ValueError("build the study image first")
    output.mkdir(exist_ok=False)
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(lambda r: verify(r, image, output, warnings), rows))
    (output / "truth.json").write_text(json.dumps({"image": image, "cases": results}, indent=2))


if __name__ == "__main__":
    main()
