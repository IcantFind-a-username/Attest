"""How an environment is taken apart, so that both trees supply their own modules."""

from __future__ import annotations

import json
import subprocess
import sys
import time
import tomllib
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest

from attest.review import environment
from attest.review.environment import (
    EnvironmentUnavailable,
    _compared,
    _extras,
    _separate,
    import_roots,
    one_spelling,
    project_dir,
)
from attest.review.sandbox import Interpreter, Sandbox, export_repository
from attest.review.toolchains import SUBMODULES


def test_the_changed_project_of_a_monorepo_is_the_one_prepared() -> None:
    files = ["pyproject.toml", "core/pyproject.toml", "core/src/a.py", "tools/x.py"]
    assert project_dir(files, ["core/src/a.py", "core/src/b.py", "tools/x.py"]) == "core"
    assert project_dir(files, ["tools/x.py", "README.md"]) == ""
    assert project_dir(files, ["README.md"]) == ""


def test_import_roots_follow_the_built_modules() -> None:
    tracked = ["core/src/pkg/__init__.py", "core/src/pkg/a.py", "tests/pkg/a.py", "plug/ext/b.py"]
    assert import_roots(tracked, ["pkg/__init__.py"]) == ["core/src"]
    assert import_roots(tracked, ["pkg/a.py", "pkg/__init__.py"]) == ["core/src"]
    assert import_roots(tracked, ["ext/b.py", "ext/generated.py"]) == ["plug"]


def _install(packages: Path, name: str, files: dict[str, str]) -> None:
    info = packages / f"{name}-1.0.dist-info"
    info.mkdir(parents=True)
    for path, text in files.items():
        (packages / path).parent.mkdir(parents=True, exist_ok=True)
        (packages / path).write_text(text)
    (info / "RECORD").write_text("".join(f"{path},,\n" for path in files))


def test_no_installed_copy_of_the_reviewed_code_is_left(tmp_path: Path) -> None:
    packages = tmp_path / "venv" / "lib" / "python3.12" / "site-packages"
    _install(packages, "my_lib", {
        "lib/__init__.py": "", "lib/a.py": "", "lib/_version.py": "v = 1", "lib/fast.so": "",
    })
    _install(packages, "my_plugin", {"plugin/__init__.py": "", "plugin/gone.py": ""})
    _install(packages, "other", {"other/__init__.py": ""})
    source = tmp_path / "source"
    projects = {"pyproject.toml": "my-lib", "plugin/pyproject.toml": "my.plugin"}
    for path, name in projects.items():
        (source / path).parent.mkdir(parents=True, exist_ok=True)
        (source / path).write_text(f'[project]\nname = "{name}"\n')
    tracked = [*projects, "src/lib/__init__.py", "src/lib/a.py", "plugin/src/plugin/__init__.py"]

    roots, released = _separate(tmp_path, source, Path("my_lib-1.0-py3-none-any.whl"), tracked)

    assert roots == ["src", "plugin/src"]
    assert released == []
    left = {p.relative_to(packages).as_posix() for p in packages.rglob("*") if p.is_file()}
    assert {path for path in left if "dist-info" not in path} == {"other/__init__.py"}
    made = tmp_path / "generated"
    kept = {p.relative_to(made).as_posix() for p in made.rglob("*") if p.is_file()}
    # what the tree lacks comes from the build; a sibling's removed module does not come back
    assert kept == {"src/lib/_version.py", "src/lib/fast.so"}


def _workspace(source: Path, projects: dict[str, str]) -> None:
    for path, name in projects.items():
        (source / path).parent.mkdir(parents=True, exist_ok=True)
        (source / path).write_text(f'[project]\nname = "{name}"\n')


def test_a_project_without_modules_gets_those_of_its_members(tmp_path: Path) -> None:
    packages = tmp_path / "venv" / "lib" / "python3.12" / "site-packages"
    wheel = Path("lib-1.0-py3-none-any.whl")
    projects = {"pyproject.toml": "lib", "slim/pyproject.toml": "lib-slim"}
    _workspace(tmp_path / "source", projects)
    _install(packages, "lib", {})
    with pytest.raises(EnvironmentUnavailable):
        _separate(tmp_path, tmp_path / "source", wheel, [*projects])
    _install(packages, "lib_slim", {"lib/__init__.py": ""})

    found = _separate(tmp_path, tmp_path / "source", wheel, [*projects, "slim/lib/__init__.py"])

    assert found == (["slim"], [])
    assert not (packages / "lib/__init__.py").exists()


def test_a_compiled_sibling_stays_as_released_and_its_changes_are_a_gap(tmp_path: Path) -> None:
    packages = tmp_path / "venv" / "lib" / "python3.12" / "site-packages"
    projects = {"pyproject.toml": "lib", "core/pyproject.toml": "lib_core"}
    _workspace(tmp_path / "source", projects)
    _install(packages, "lib", {"lib/__init__.py": ""})
    _install(packages, "lib_core", {"lib_core/__init__.py": "", "lib_core/fast.so": ""})
    tracked = [*projects, "lib/__init__.py", "core/python/lib_core/__init__.py"]

    roots, released = _separate(
        tmp_path, tmp_path / "source", Path("lib-1.0-py3-none-any.whl"), tracked
    )

    assert (roots, released) == ([""], ["core"])
    assert (packages / "lib_core/__init__.py").exists()
    python = Interpreter("python", "", str(packages), roots)
    assert not _compared(python, released, ["lib/__init__.py"]).gaps
    assert "core/python/x.py" in _compared(python, released, ["core/python/x.py"]).gaps[0]


def test_extras_are_read_from_the_wheel(tmp_path: Path) -> None:
    wheel = tmp_path / "a-1-py3-none-any.whl"
    needs = (
        "PyYAML>=5.1", "click>=7", "h2==4; extra == 'http2'", "click==8; extra == 'http2'",
        "pyyaml==5.1; extra == 'min-versions'", 'click==7.0 ; extra == "min-versions"',
        "babel==2.9; extra == 'min-versions'", "cudf-cu12>=24; extra == 'gpu'",
    )
    lines = [f"Provides-Extra: {name}" for name in ("http2", "min-versions", "gpu")]
    lines += [f"Requires-Dist: {need}" for need in needs]
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("a-1.dist-info/METADATA", "\n".join(["Name: a", *lines, "", "text"]))
    # not the one that holds the project's own needs at their oldest versions
    assert _extras(wheel) == (["http2", "gpu"], ["cudf-cu12"])


def test_an_extra_with_two_spellings_keeps_the_first() -> None:
    text = """[project]
name = "a"
[project.optional-dependencies]
ms-sql = ["pyodbc"]  # the new name
cli = [
    "a[ms-sql]",
]
ms_sql = [
    "pyodbc",
]
"Cli" = ["b"]
web = ["c"]
[tool.x]
cli = 1
CLI = 2
"""
    kept = tomllib.loads(one_spelling(text))
    assert kept["project"]["optional-dependencies"] == {
        "ms-sql": ["pyodbc"], "cli": ["a[ms-sql]"], "web": ["c"]
    }
    assert kept["tool"] == {"x": {"cli": 1, "CLI": 2}}


def test_extras_that_contradict_each_other_do_not_stop_the_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wheel = tmp_path / "a-1-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        extras = "".join(f"Provides-Extra: {name}\n" for name in ("testing", "r_t_d", "cli"))
        archive.writestr("a-1.dist-info/METADATA", f"Name: a\n{extras}\ntext\n")
    tried: list[str] = []

    def install(_: Any, python: str, *what: str) -> None:
        tried.append(next(part for part in what if part.startswith(str(wheel))))
        if "testing" in tried[-1] and "r_t_d" in tried[-1]:
            raise environment.EnvironmentUnavailable(
                "pip install failed:\nAnd because you require a[testing] and a[r-t-d], we can "
                "conclude that your requirements are unsatisfiable."
            )

    monkeypatch.setattr(environment._Builder, "install", install)
    said: list[str] = []
    environment._Builder(tmp_path, tmp_path, "", tmp_path).install_project(wheel, said.append)
    assert tried == [f"{wheel}[testing,r_t_d,cli]", f"{wheel}[testing,cli]"]
    assert said == ["left out, because it contradicts the rest: the extra r_t_d"]


def test_the_declared_needs_are_all_installed_and_given_up_step_by_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'a'\n[dependency-groups]\ntests = ['pytest']\nflask = ['flask']\n"
    )
    for name in ("requirements/test/requirements.txt", "requirements-dev.txt"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("responses\n")
    faults = [
        "Building source distributions is disabled, but attempted to build `from-git`",
        "Because a:flask depends on b<2 and a:tests depends on b>=2",
        "Because responses was not found",
    ]
    tried: list[str] = []

    def install(_: Any, python: str, *what: str) -> None:
        tried.append(" ".join(what[2:]).replace("/src/pyproject.toml", ""))
        if len(tried) <= len(faults):
            raise environment.EnvironmentUnavailable(faults[len(tried) - 1])

    monkeypatch.setattr(environment._Builder, "install", install)
    said: list[str] = []
    environment._Builder(tmp_path, tmp_path, "", tmp_path).install_project(None, said.append)
    own, files = "pytest -r pyproject.toml --all-extras", "-r requirements/test/requirements.txt"
    everything = f"{own} --group :tests --group :flask {files}"
    assert tried == [everything, everything, f"{own} --group :tests {files}", own]
    assert (tmp_path / "skipped.txt").read_text() == "from-git"
    assert len(said) == 3

    (tmp_path / "requirements/test/requirements.txt").unlink()
    builder = environment._Builder(tmp_path, tmp_path, "", tmp_path)
    assert builder.requirement_files() == ["requirements-dev.txt"]


def test_needs_named_only_for_another_tool_are_installed(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[build-system]\nrequires = []\n")
    (tmp_path / "tox.ini").write_text(
        "[more]\ndeps =\n    {[testenv]deps}\n    attrs\n[testenv]\ndeps =\n    {[more]deps}\n"
        "    sybil >= 9  # for the documents\n    {full,http}: twisted\n    py310: old\n"
        "    lowest: w3lib==1.17\n    git+https://example.org/a.git\n    {toxinidir}/b\n"
        "[testenv:docs]\ndeps = sphinx\n"
    )
    assert environment.DECLARATIONS.fullmatch("tox.ini")
    builder = environment._Builder(tmp_path, tmp_path, "", tmp_path)
    assert builder.needs() == [["-r", "tool-needs.txt"], []]
    assert (tmp_path / "tool-needs.txt").read_text() == "sybil >= 9\ntwisted\nattrs\n"
    (tmp_path / "pyproject.toml").write_text(
        "[build-system]\nrequires = []\n[tool.hatch.envs]\ndocs.dependencies = ['sphinx']\n"
        "dev.dependencies = ['beautifulsoup4>=4', 'a @ git+https://example.org/a.git']\n"
        "[tool.poetry]\ndev-dependencies.isort = '*'\n[tool.poetry.group.test.dependencies]\n"
        "freezegun = '^1.2'\nlocal = {path = '../local'}\n"
        "uvicorn = {version = '*', extras = ['standard']}\n"
    )
    (tmp_path / "tox.ini").unlink()
    builder = environment._Builder(tmp_path, tmp_path, "", tmp_path)
    assert builder.needs() == [["-r", "tool-needs.txt"], []]
    listed = "beautifulsoup4>=4\nisort\nfreezegun\nuvicorn[standard]\n"
    assert (tmp_path / "tool-needs.txt").read_text() == listed
    (tmp_path / "requirements-test.txt").write_text("pytest\n")  # what is written for pip is enough
    assert builder.needs() == [["-r", "requirements-test.txt"], []]


def test_a_pytest_that_does_not_start_is_replaced_with_its_plugins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("pytest-3.10.1", "pytest_cov-2.9.0", "py-1.5.4", "pyasn-1.6"):
        (tmp_path / f"venv/lib/python3.12/site-packages/{name}.dist-info").mkdir(parents=True)
    installed: list[tuple[str, ...]] = []
    works = False

    def run(*_: Any, **__: Any) -> None:
        if not works:
            raise environment.EnvironmentUnavailable("No module named 'imp'")

    monkeypatch.setattr(environment._Builder, "run", run)
    monkeypatch.setattr(environment._Builder, "install", lambda *args: installed.append(args[2:]))
    builder = environment._Builder(tmp_path, tmp_path, "", tmp_path)
    said: list[str] = []
    builder.working_pytest(tmp_path / "pytest_cov-2.9.0-py3-none-any.whl", said.append)
    assert (installed, said) == ([], [])  # never the project under review
    builder.working_pytest(tmp_path / "a-1-py3-none-any.whl", said.append)
    assert installed == [("--upgrade", "py", "pytest", "pytest-cov")] and len(said) == 1
    works = True
    builder.working_pytest(None, said.append)
    assert len(installed) == 1


def test_a_project_with_c_code_gets_a_python_that_can_compile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    builder = environment._Builder(tmp_path, tmp_path, "", tmp_path)
    Path(builder.python, "lib", "python3.12").mkdir(parents=True)
    fault = "error: This error likely indicates that a library that provides `Python.h` is needed"
    steps: list[tuple[str, ...]] = []

    def run(self: Any, *args: str, network: bool, program: str = "/opt/uv") -> None:
        steps.append(args)
        if args[0] == "-c":
            Path(args[2]).write_text("[]")
        elif args[0] == "build":
            if fault and not (self.which and "Python.h" in fault):
                raise environment.EnvironmentUnavailable(fault)
            (tmp_path / "wheel").mkdir(exist_ok=True)
            (tmp_path / "wheel" / "a-1-cp312-cp312-linux_x86_64.whl").touch()

    monkeypatch.setattr(environment._Builder, "run", run)
    said: list[str] = []
    assert builder.wheel(said.append).name.startswith("a-1-")
    ready_made = ("venv", "--managed-python", "--python", "3.12")
    places = [builder.python, str(tmp_path / "build-venv")]
    assert [step for step in steps if step[0] == "venv"][1:] == [(*ready_made, p) for p in places]
    assert len(said) == 1

    fault, builder.which = "error: expected ';'", ()  # a fault of the project's own code
    Path(builder.python, "lib", "python3.12").mkdir(parents=True)
    with pytest.raises(environment.EnvironmentUnavailable, match="expected"):
        builder.wheel(said.append)
    assert len(said) == 1


def test_the_installed_packages_are_compiled_once_for_all_replays(tmp_path: Path) -> None:
    """A replay cannot keep what it compiles, so each one would compile every import again."""
    venv = [sys.executable, "-m", "venv", "--without-pip", str(tmp_path / "venv")]
    subprocess.run(venv, check=True)
    packages = next((tmp_path / "venv" / "lib").glob("python*/site-packages"))
    for name, text in {"used.py": "", "tests/case.py": "", "template.py": "{{ name }} ="}.items():
        (packages / "demo" / name).parent.mkdir(parents=True, exist_ok=True)
        (packages / "demo" / name).write_text(text)
    environment._Builder(tmp_path, tmp_path, "", Path("/dev/null")).compile_packages()
    assert [path.name.split(".")[0] for path in packages.rglob("*.pyc")] == ["used"]


def test_two_reviews_of_one_project_build_its_environment_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\nversion = '1'\n")
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "one"], check=True)
    builds: list[Path] = []

    def build(*args: Any) -> None:
        target: Path = args[4]
        builds.append(target)
        time.sleep(0.2)
        target.mkdir()
        python = asdict(Interpreter.inspect(sys.executable))
        (target / "ready.json").write_text(json.dumps({"python": python, "released": []}))

    monkeypatch.setattr(environment, "_install", build)
    monkeypatch.setattr(environment.shutil, "which", lambda _: "/usr/bin/true")
    with ThreadPoolExecutor(2) as pool:
        both = list(pool.map(lambda _: environment.prepare(tmp_path, "HEAD", "HEAD"), range(2)))
    assert both[0] == both[1]
    assert len(builds) == 1


def test_each_side_runs_the_modules_compiled_from_its_own_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "pyproject.toml").write_text("[project]\nname = 'demo'\nversion = '1'\n")
    for text in ("old", "new"):
        (repo / "fast.c").write_text(text)
        (repo / "slow.py").write_text(text)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-qm", text], check=True)
    said = subprocess.run([*git, "rev-parse", "HEAD^", "HEAD"], capture_output=True, text=True)
    base, head = said.stdout.split()

    def build(repo: Path, sha: str, *args: Any) -> None:
        if sha == broken:
            raise EnvironmentUnavailable("no compiler")
        made = args[2] / "generated"
        made.mkdir(parents=True)
        source = subprocess.run([*git, "show", f"{sha}:fast.c"], capture_output=True, check=True)
        (made / "fast.so").write_bytes(source.stdout)
        python = {**asdict(Interpreter.inspect(sys.executable)), "generated": str(made)}
        (args[2] / "ready.json").write_text(json.dumps({"python": python, "released": []}))

    monkeypatch.setattr(environment, "_install", build)
    monkeypatch.setattr(environment.shutil, "which", lambda _: "/usr/bin/true")
    broken = base
    python = environment.prepare(repo, base, head)
    assert "fast.c" in python.gaps[0]
    broken = ""
    python = environment.prepare(repo, base, head)
    assert not python.gaps
    for side, sha, text in (("base", base, "old"), ("head", head, "new")):
        export_repository(repo, sha, tmp_path / side, python.of(side))
        assert (tmp_path / side / "fast.so").read_text() == text


def test_a_rust_extension_is_built_offline_from_fetched_crates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("src/core/Cargo.toml", "src/Cargo.toml", "src/Cargo.lock", ".gitmodules"):
        (tmp_path / "src" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "src" / name).touch()
    monkeypatch.setattr(environment, "programs", lambda _: (["/opt/rust"], ["/opt/rust/bin"]))
    calls: list[list[str]] = []

    def run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(environment.subprocess, "run", run)
    builder = environment._Builder(tmp_path / "out", tmp_path / "src", "", tmp_path)
    builder.fetch()

    assert " ".join(calls[0]).endswith(f" sh -c cd /src && {SUBMODULES}")
    assert calls[1][-4:] == ["cargo", "fetch", "--manifest-path", "/src/src/Cargo.toml"]
    assert len(calls) == 2
    assert all("--share-net" in argv for argv in calls)
    assert "/opt/rust/bin:/usr/bin:/bin" in calls[0]


def test_a_replay_sees_the_certificates_and_a_user_of_its_own_only(tmp_path: Path) -> None:
    """pygit2 cannot be imported without the first, the tests of virtualenv ask for the second."""
    (tmp_path / "head").mkdir()
    sandbox = Sandbox(tmp_path, Interpreter.inspect(sys.executable))
    source = (
        "import getpass, os, pwd; print(getpass.getuser(), pwd.getpwuid(os.getuid()).pw_dir)\n"
        "print(*sorted(os.listdir('/etc')), os.listdir('/etc/ssl'), end='')"
    )
    assert sandbox.script("head", source).output == (
        "dev /home/dev\nalternatives hosts passwd ssl ['certs']"
    )
