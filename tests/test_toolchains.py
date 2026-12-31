"""A change is run with the programs of its own languages, prepared from its lock files."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from attest.review.sandbox import Sandbox
from attest.review.toolchains import languages, plan

pytestmark = pytest.mark.skipif(shutil.which("bwrap") is None, reason="needs bubblewrap")


def needs(program: str) -> pytest.MarkDecorator:
    return pytest.mark.skipif(shutil.which(program) is None, reason=f"needs {program}")


def trees(tmp_path: Path, base: dict[str, str], head: dict[str, str]) -> Path:
    for side, files in (("base", base), ("head", head)):
        for name, text in files.items():
            path = tmp_path / side / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
    return tmp_path


def test_the_languages_are_those_of_the_changed_files() -> None:
    tracked = ["pyproject.toml", "app/x.py", "web/package.json", "web/a.ts", "web/a.html"]
    assert languages(tracked, ["app/x.py"]) == ["python"]
    assert languages(tracked, ["app/x.py", "web/a.ts"]) == ["python", "node"]
    assert languages(tracked, ["web/a.html"]) == ["python", "node"]  # by the projects around it
    assert languages(["Main.zig"], ["Main.zig"]) == []


@needs("node")
def test_a_project_is_prepared_where_its_lock_file_lies() -> None:
    tracked = ["package.json", "package-lock.json", "a/package.json", "a/x.js", "b/yarn.lock"]
    steps = plan(tracked, ["a/x.js"], setup="make tables").steps
    assert [(step.where, step.network) for step in steps] == [("", True), ("", False), ("", True)]
    assert steps[0].command.startswith("npm ci --ignore-scripts")
    assert steps[-1].command == "make tables"
    assert not plan(["x.py", "pyproject.toml"], ["x.py"]).steps


@needs("node")
def test_a_script_runs_next_to_the_modules_of_the_tree(tmp_path: Path) -> None:
    files = {"package.json": "{}", "x.js": "exports.f = () => 1"}
    place = trees(tmp_path, files, {**files, "x.js": "exports.f = () => 2"})
    sandbox = Sandbox(place, None, plan(list(files), ["x.js"]))
    script = "console.log(require('./x.js').f()); require('fs').writeFileSync('x.js', '')"
    for side, value in (("base", "1"), ("head", "2"), ("head", "2")):  # a run leaves nothing
        assert sandbox.script(side, script, ".js").output == value
    assert not (place / "head" / "repro.js").exists()
    assert "no program for '.py'" in sandbox.script("head", "print(1)").output


@needs("go")
def test_a_compiled_project_is_built_once_and_run_without_a_network(tmp_path: Path) -> None:
    files = {"go.mod": "module x\n\ngo 1.21\n", "main.go": "package main\nfunc main() {}\n"}
    changed = files["main.go"].replace("{}", '{ println("new") }')
    place = trees(tmp_path, files, {**files, "main.go": changed})
    tools = plan(list(files), ["main.go"])
    sandbox = Sandbox(place, None, tools)
    for side in ("base", "head"):
        for step in tools.steps:
            done = sandbox.prepare(side, step)
            assert done.exit_code == 0, done.output
    assert sandbox.command("base", ["go", "run", "."]).output == ""
    assert sandbox.command("head", ["go", "run", "."]).output == "new"
    script = "go run . 2>&1 | awk '{ print toupper($1) }'"
    assert sandbox.script("head", script, ".sh").output == "NEW"
