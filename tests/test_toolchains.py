"""A change is run with the programs of its own languages, prepared from its lock files."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from attest.review import toolchains
from attest.review.sandbox import Sandbox, export_repository
from attest.review.toolchains import SUBMODULES, languages, plan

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


def git(repo: Path, *args: str) -> str:
    who = ("-c", "user.name=t", "-c", "user.email=t@localhost", "-c", "protocol.file.allow=always")
    done = subprocess.run(["git", "-C", str(repo), *who, *args], capture_output=True, check=True)
    return done.stdout.decode().strip()


def test_a_tree_is_exported_whole_as_a_commit_with_its_nearest_tag(tmp_path: Path) -> None:
    part, repo, out = tmp_path / "part", tmp_path / "repo", tmp_path / "out"
    for place in (part, repo):
        place.mkdir()
        git(place, "init", "-q", "-b", "main")
        (place / "a.txt").write_text("a")
        git(place, "add", "-A")
        git(place, "commit", "-q", "-m", "one")
    git(repo, "tag", "v1.2.0")
    (repo / "tests").mkdir()
    (repo / "tests" / "t.php").write_text("<?php")
    (repo / ".gitattributes").write_text("/tests/ export-ignore\n")
    (repo / "away").symlink_to("/etc/passwd")
    (repo / "near").symlink_to("a.txt")
    git(repo, "submodule", "--quiet", "add", str(part), "part")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "two")
    export_repository(repo, git(repo, "rev-parse", "HEAD"), out)
    # what a release would leave out is there; a link to a place outside the tree is not
    assert sorted(git(out, "ls-files").splitlines()) == [
        ".gitattributes", ".gitmodules", "a.txt", "near", "part", "tests/t.php",
    ]
    assert git(out, "describe", "--exact-match", "--tags") == "v1.2.0"
    assert git(out, "ls-files", "-s", "part").split()[1] == git(part, "rev-parse", "HEAD")
    subprocess.run(["sh", "-ec", f"git -c protocol.file.allow=always {SUBMODULES[4:]}"], cwd=out,
                   check=True)
    assert (out / "part" / "a.txt").read_text() == "a"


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


def test_code_of_a_change_never_runs_with_a_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(toolchains, "_installed", lambda row: ([], [], ["some version"]))
    tracked = ["Gemfile", "lib/a.rb", "src/App.sln", "src/a/A.csproj", "src/a/A.cs", ".gitmodules"]
    tools = plan(tracked, ["lib/a.rb", "src/a/A.cs"])
    named = [(step.where, step.label.split(": ")[-1], step.network) for step in tools.of("base")]
    assert named == [
        ("", "the submodules", True), ("", "resolve", True), ("", "build", False),
        ("src", "resolve", True), ("src", "build", False),
    ]
    # a package manager that runs the project's files gets a network for merged code only
    assert [n for n in named if n[1] != "resolve"] == [
        (step.where, step.label.split(": ")[-1], step.network) for step in tools.of("head")
    ]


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


@needs("node")
def test_a_test_reaches_its_own_server_and_nothing_else(tmp_path: Path) -> None:
    files = {"package.json": "{}", "x.js": ""}
    sandbox = Sandbox(trees(tmp_path, files, files), None, plan(list(files), ["x.js"]))
    script = """
    const server = require("http").createServer((_, answer) => answer.end("served")).listen(0);
    server.on("listening", async () => {
        const own = await fetch(`http://localhost:${server.address().port}`);
        const other = await fetch("http://1.1.1.1").then(() => "reached", () => "unreachable");
        console.log(await own.text(), other);
        process.exit();
    });
    """
    assert sandbox.script("head", script, ".js").output == "served unreachable"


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
