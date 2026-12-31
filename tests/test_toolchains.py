"""A change is run with the programs of its own languages, prepared from its lock files."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from attest.review import toolchains
from attest.review.kept import kept
from attest.review.sandbox import Interpreter, Sandbox, export_repository
from attest.review.toolchains import SUBMODULES, Step, Toolchains, languages, plan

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
    assert languages(["Main.nim"], ["Main.nim"]) == []


def test_a_change_in_several_languages_prepares_each_of_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(toolchains, "_installed", lambda row: ([], [], ["some version"]))
    tracked = ["go.mod", "a.go", "web/package.json", "web/a.ts", "ml/pyproject.toml", "ml/a.py"]
    tools = plan(tracked, ["a.go", "web/a.ts", "ml/a.py"])
    assert tools.python and {step.where for step in tools.steps} == {"", "web"}
    # what calls the changed code is prepared with it, when it is an extension of that project
    gem = ["Gemfile", "ext/parser.c", "lib/a.rb"]
    assert languages(gem, ["ext/parser.c"]) == ["ruby", "c"]
    assert languages(gem, ["lib/a.rb"]) == ["ruby"]
    assert languages(["pyproject.toml", "Cargo.toml", "src/a.rs"], ["src/a.rs"]) == [
        "python", "rust",
    ]
    assert not plan(gem, ["ext/parser.c"]).gaps
    assert plan(["BUILD", "a.c"], ["a.c"]).gaps == [
        "Attest found no build file for the changed c code, so it was not built"
    ]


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
        ("src", "fetch", True), ("src", "resolve", True), ("src", "build", False),
    ]
    # a package manager that runs the project's files gets a network for merged code only
    assert [n for n in named if n[1] != "resolve"] == [
        (step.where, step.label.split(": ")[-1], step.network) for step in tools.of("head")
    ]


def test_code_that_no_row_prepares_is_named() -> None:
    tracked = ["src/a.nim", "tests/b.nims", "a.css", "Dockerfile", "README", "src/jvmTest/a.zip"]
    assert plan(tracked, tracked).gaps == [
        "Attest does not prepare projects with .nim files, so their code ran with the programs of "
        "this machine only, if at all"
    ]
    assert not plan(tracked, tracked, "nimble install").gaps  # the operator has seen to it
    assert not plan(tracked, tracked[2:]).gaps


def test_a_language_whose_program_is_missing_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(toolchains, "_installed", lambda row: ([], [], []))
    for path in ("a.ps1", "lib/a.lua"):  # no row of theirs prepares a project here
        assert len(plan([path], [path]).gaps) == 1, path
    assert not plan(["a.sh", "a.py"], ["a.sh", "a.py"]).gaps


@pytest.mark.parametrize(("marker", "changed", "language"), [
    ("Package.swift", "Sources/A/a.swift", "swift"),
    ("Project.toml", "src/A.jl", "julia"),
    ("rebar.config", "src/a.erl", "erlang"),
    ("erlang.mk", "src/a.erl", "erlang"),
    ("deps.edn", "src/a.clj", "clojure"),
    ("project.clj", "src/a.cljc", "clojure"),
    ("a-dev-1.rockspec", "lua/a.lua", "lua"),
    ("A.psd1", "Public/a.ps1", "powershell"),
])
def test_a_project_of_a_smaller_language_is_prepared_too(
    marker: str, changed: str, language: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(toolchains, "_installed", lambda row: ([], [], ["some version"]))
    tools = plan([marker, changed], [changed])
    assert languages([marker, changed], [changed]) == [language] and not tools.gaps
    assert any(step.network for step in tools.of("base"))


def test_a_makefile_next_to_a_python_project_is_not_the_build_of_its_extension() -> None:
    changed = ["ext/speed.c"]
    alone = plan(["Makefile", *changed], changed)
    assert [step.label for step in alone.steps] == ["c project at the root: build"]
    beside = plan(["Makefile", "pyproject.toml", *changed], changed)
    assert beside.python and not beside.steps and not beside.gaps


def test_a_build_file_next_to_a_project_of_another_language_is_left_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(toolchains, "_installed", lambda row: ([], [], ["some version"]))
    marks = ["Package.swift", "CMakeLists.txt"]
    for changed, language in ([*marks, "a.swift"], "swift"), (["speed.c"], "c"):
        tools = plan([*marks, *changed], changed)
        assert {step.label.split()[0] for step in tools.steps} == {language} and not tools.gaps


@pytest.mark.parametrize(("marker", "host"), [
    ("go.mod", "go"), ("Cargo.toml", "rust"), ("rebar.config", "erlang"), ("a-1-1.rockspec", "lua"),
])
def test_c_code_inside_a_project_of_another_language_is_built_with_it(
    marker: str, host: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(toolchains, "_installed", lambda row: ([], [], ["some version"]))
    tools = plan([marker, "Makefile", "src/speed.c"], ["src/speed.c"])
    assert {step.label.split()[0] for step in tools.of("base")} == {host} and not tools.gaps


def test_a_program_is_shown_with_what_it_needs_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / ".dotnet" / "sdk").mkdir(parents=True)
    (home / ".dotnet" / "certificates").mkdir()
    program = home / ".dotnet" / "dotnet"
    program.write_text("#!/bin/sh\necho 8.0.1\n")
    program.chmod(0o755)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", f"{program.parent}:/usr/bin:/bin")
    row = {"tools": ["dotnet"], "beside": ["sdk", "shared"]}
    assert toolchains._installed(row) == (
        [program, program.parent / "sdk"], [program.parent], ["dotnet 8.0.1"]
    )


def test_a_large_project_is_built_only_as_far_as_the_change_needs(tmp_path: Path) -> None:
    kind = {"marker": "pom.xml", "module": "pom.xml", "build": "echo $MODULES"}
    names = toolchains._folders(["pom.xml", "a/pom.xml", "b/c/pom.xml", "d/pom.xml", "x y/pom.xml"])

    def told(home: str, *changed: str) -> str:
        script = toolchains._parts(home, kind, changed, names) + "echo $MODULES"
        done = subprocess.run(["sh", "-ec", script], cwd=tmp_path, capture_output=True, text=True)
        return done.stdout.strip()

    for name in ("a", "b/c"):
        (tmp_path / name).mkdir(parents=True)
    assert told("", "a/src/A.java", "a/B.java", "b/c/C.java") == "./a ./b/c"
    assert told("", "a/src/A.java", "d/D.java") == "./a"  # not there on this side
    assert told("", "d/D.java") == ""
    assert told("", "a/src/A.java", "README") == ". ./a"
    assert told("", "a/src/A.java", "x y/D.java") == ""
    assert told("b", "a/src/A.java") == ""


@needs("node")
@pytest.mark.parametrize(("changed", "built"), [
    (["web/a/x.ts"], "--filter {./a}... run --if-present build"),
    (["web/a/x.ts", "web/plain/y.ts"], "run --if-present build"),  # one that the root builds
    (["web/a/x.ts", "web/tsconfig.ts"], "run --if-present build"),
])
def test_of_a_workspace_only_the_changed_packages_and_their_needs_are_built(
    tmp_path: Path, changed: list[str], built: str
) -> None:
    files = {
        "web/pnpm-lock.yaml": "", "web/tsconfig.ts": "", "web/a/x.ts": "", "web/plain/y.ts": "",
        "web/package.json": '{"scripts": {"build": "all"}}', "web/plain/package.json": "{}",
        "web/a/package.json": '{"type": "module", "scripts": {"build": "one"}}',
    }
    tools = plan(list(files), changed)
    sandbox = Sandbox(trees(tmp_path, files, files), None, tools)
    pnpm = tmp_path / "home" / "tools" / "bin" / "pnpm"
    pnpm.parent.mkdir(parents=True)
    pnpm.write_text('#!/bin/sh\necho "$@"\n')
    pnpm.chmod(0o755)
    done = sandbox.prepare("base", tools.steps[-1])
    assert done.output.splitlines() == ["rebuild", built] and done.exit_code == 0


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


def test_an_extension_is_linked_against_the_python_of_the_project(tmp_path: Path) -> None:
    compiler = shutil.which("gcc")
    if not compiler:
        pytest.skip("no compiler here")
    trees, python = tmp_path / "trees", tmp_path / "python"
    (trees / "head").mkdir(parents=True)
    (python / "lib").mkdir(parents=True)
    library = ["-shared", "-xc", "-", "-o", str(python / "lib" / "libpython3.99.so")]
    subprocess.run([compiler, *library], input="int answer(void) { return 42; }", text=True,
                   check=True)
    (trees / "head" / "m.c").write_text("int answer(void); int main(void) { return answer(); }")
    interpreter = Interpreter(str(python / "bin" / "python"), str(python), str(python / "lib"))
    done = Sandbox(trees, interpreter).command(
        "head", ["sh", "-ec", "gcc m.c -lpython3.99 -o m && ./m"]
    )
    assert done.exit_code == 42, done.output


@needs("cargo")
@pytest.mark.parametrize(("more", "built"), [("", False), ('bindings = "bin"', True)])
def test_a_crate_that_is_only_an_extension_is_left_to_its_python_project(
    tmp_path: Path, more: str, built: bool
) -> None:
    files = {
        "Cargo.toml": "not a manifest", "lib.rs": "",
        "pyproject.toml": f'[build-system]\nbuild-backend = "maturin"\n[tool.maturin]\n{more}',
    }
    tools = plan(list(files), ["lib.rs"])
    assert tools.steps[-1].label == "rust project at the root: build"
    done = Sandbox(trees(tmp_path, files, files), None, tools).prepare("base", tools.steps[-1])
    assert done.exit_code == (101 if built else 0), done.output


def test_a_build_goes_on_from_what_base_left_now_or_in_the_last_review(tmp_path: Path) -> None:
    files = {"same.c": "1", "other.c": "1"}
    build = "mkdir -p out; [ -f out/log ] || touch out/log; find *.c -newer out/log >> out/log"
    tools = Toolchains(steps=[Step("", "build", build, network=False, keep="out")])
    first = Sandbox(trees(tmp_path / "1", files, {**files, "other.c": "2"}), None, tools)
    assert first.prepare_both() == {}
    assert first.command("base", ["cat", "out/log"]).output == ""
    assert first.command("head", ["cat", "out/log"]).output == "other.c"
    # the next change starts from a main branch on which another file is new
    later = trees(tmp_path / "2", {**files, "same.c": "2"}, {**files, "same.c": "2"})
    second = Sandbox(later, None, tools, earlier=first.trees / "base")
    assert second.prepare_both() == {}
    assert second.command("base", ["cat", "out/log"]).output == "same.c"
    assert second.command("head", ["cat", "out/log"]).output == "same.c"


def test_nothing_of_head_reaches_base_or_the_next_review(tmp_path: Path) -> None:
    write = 'echo "$(cat who)" >> ~/log; cat ~/log'
    tools = Toolchains(steps=[Step("", "build", write, network=False)])
    kept = tmp_path / "kept"
    place = trees(tmp_path / "change", {"who": "base"}, {"who": "head"})
    sandbox = Sandbox(place, None, tools, home=kept)
    assert sandbox.prepare_both() == {}
    assert sandbox.command("head", ["sh", "-c", "echo script >> ~/log; cat ~/log"]).output == (
        "base\nhead\nscript"
    )
    assert sandbox.command("base", ["sh", "-c", "cat ~/log"]).output == "base"
    assert (kept / "log").read_text() == "base\n"


def test_after_a_step_that_was_cut_off_the_rest_of_its_project_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("attest.review.sandbox.STEP_TIMEOUT_S", 2)
    tools = Toolchains(steps=[
        Step("", "slow: resolve", "sleep 60", network=True, base_only=True),
        Step("", "slow: build", "true", network=False),
        Step("", "other: build", "touch done", network=False),
    ])
    said: list[str] = []
    sandbox = Sandbox(trees(tmp_path, {"a": ""}, {"a": ""}), None, tools)
    failed = sandbox.prepare_both(said.append)
    assert [(step.label, [*sides]) for step, sides in failed.items()] == [
        ("slow: resolve", ["base"])
    ]
    assert said == ["base: slow: resolve", "base: other: build", "head: other: build"]


def test_what_is_kept_serves_one_review_at_a_time_and_is_given_up_when_in_doubt(
    tmp_path: Path,
) -> None:
    def review(version: str, *failed: str) -> bool:
        with kept(tmp_path, [version]) as place:
            assert place
            with kept(tmp_path, [version]) as other:
                assert other is None
            there = (place.home / "file").exists()
            (place.home / "file").touch()
            (place.home / "file").parent.chmod(0o500)  # as Go leaves its modules
            place.failed = [*failed]
        return there

    assert not review("1")
    assert review("1")
    assert not review("2")  # other programs
    assert review("2", "build")  # a new failure may be the fault of what was kept
    assert not review("2", "build")
    assert review("2", "build")  # it fails without it as well


@needs("go")
def test_of_a_go_project_only_the_changed_packages_and_their_needs_are_compiled(
    tmp_path: Path,
) -> None:
    files = {
        "go.mod": "module x\n\ngo 1.21\n", "a/a.go": 'package a\nimport _ "x/b"\n',
        "a/a_test.go": 'package a\nimport ("fmt"; "testing")\n'
                       'func TestA(*testing.T) { fmt.Printf("%d", "") }\n',
        "b/b.go": "package b\n", "apart/c.go": "package broken?\n",
    }
    broken = {**files, "a/a_test.go": "package a\nvar x int = nil\n"}
    sandbox = Sandbox(trees(tmp_path, files, broken), None, plan(list(files), ["a/a.go"]))
    (failed,) = sandbox.prepare_both().values()
    assert list(failed) == ["head"] and "a/a_test.go:2" in failed["head"].output
    # `go test` would also run vet over all packages again, and refuse this test for its style
    assert sandbox.command("base", ["go", "test", "./a"]).exit_code == 0


@needs("go")
def test_a_compiled_project_is_built_once_and_run_without_a_network(tmp_path: Path) -> None:
    files = {"go.mod": "module x\n\ngo 1.21\n", "main.go": "package main\nfunc main() {}\n"}
    changed = files["main.go"].replace("{}", '{ println("new") }')
    place = trees(tmp_path, files, {**files, "main.go": changed})
    tools = plan(list(files), ["main.go"])
    sandbox = Sandbox(place, None, tools)
    assert sandbox.prepare_both() == {}
    assert sandbox.command("base", ["go", "run", "."]).output == ""
    assert sandbox.command("head", ["go", "run", "."]).output == "new"
    script = "go run . 2>&1 | awk '{ print toupper($1) }'"
    assert sandbox.script("head", script, ".sh").output == "NEW"
