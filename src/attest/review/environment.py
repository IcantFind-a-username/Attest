"""Prepare an interpreter with a project's dependencies, so that any project can be reviewed.

No step has both a network and foreign code to run:

1. network, no code: fetch the project's build tools as ready-made wheels, and the sources of
   its submodules and Rust crates;
2. no network: the project's own build runs and makes a wheel;
3. network, no code: install that wheel's dependencies, again only as ready-made wheels.

The modules of every project in the repository are then taken out of the installed packages. They
must come from the base or head tree; a copy left behind would answer for both sides and hide every
difference.
"""

from __future__ import annotations

import configparser
import contextlib
import fcntl
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import tomllib
import zipfile
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import asdict, replace
from pathlib import Path, PurePosixPath
from typing import Any

from attest.review.sandbox import (
    NETWORK_FILES,
    Interpreter,
    SandboxUnavailable,
    export_repository,
    require_sandbox,
    system_mounts,
)
from attest.review.toolchains import SUBMODULES, programs

STEP_TIMEOUT_S = 1800
COMPILED = (".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".pyx", ".pxd", ".pxi", ".rs", ".f90")
DECLARATIONS = re.compile(
    r"(.*/)?(pyproject\.toml|setup\.(py|cfg)|tox\.ini|Cargo\.(toml|lock)|CMakeLists\.txt"
    r"|meson\.build|\.gitmodules"
    r"|([^/]*requirements[^/]*|requirements/.*)\.(txt|in))"
)
REQUIREMENTS = (
    "*requirements*.txt", "requirements/*.txt", "requirements/*/*.txt", "tests/*requirements*.txt"
)
# a package without a wheel, and one that is named by the address of its sources
NO_WHEEL = re.compile(r"(?:Wheels are required for|attempted to build) `([A-Za-z0-9._-]+)`")
GRAPHICS = re.compile(r"-(cu|cuda)\d+x?$|-gpu$", re.IGNORECASE)
VERSION_FILES = ("version.py", "_version.py")
# what a build backend says it needs besides the declared requirements
ASK_BACKEND = """
import functools, importlib, json, sys
answer, backend, *paths = sys.argv[1:]
sys.path[:] = [*paths, *filter(None, sys.path)]
module, _, attribute = backend.partition(":")
found = importlib.import_module(module)
found = functools.reduce(getattr, filter(None, attribute.split(".")), found)
hook = getattr(found, "get_requires_for_build_wheel", lambda: [])
wanted = list(hook())
with open(answer, "w") as file:
    json.dump(wanted, file)
"""


class EnvironmentUnavailable(SandboxUnavailable):
    """The project's dependencies could not be installed, so its code cannot be run."""


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True)
    return done.stdout.decode("utf-8", errors="replace")


def project_dir(files: Sequence[str], changed: Sequence[str]) -> str:
    """The directory of the project that most changed Python files belong to; "" is the root."""
    homes = {
        str(PurePosixPath(name).parent) for name in files
        if PurePosixPath(name).name in ("pyproject.toml", "setup.py")
    }
    votes = Counter(
        next((str(up) for up in PurePosixPath(name).parents if str(up) in homes), ".")
        for name in changed if name.endswith(".py")
    )
    best = votes.most_common(1)[0][0] if votes else "."
    return "" if best == "." else best


def import_roots(tracked: Sequence[str], modules: Sequence[str]) -> list[str]:
    """The tree directories from which the wheel's ``modules`` are imported, the largest first."""
    by_name: dict[str, list[str]] = {}
    for path in tracked:
        by_name.setdefault(PurePosixPath(path).name, []).append(path)
    places = [
        [
            path[: -len(module)].rstrip("/") for path in by_name.get(PurePosixPath(module).name, [])
            if path == module or path.endswith("/" + module)
        ]
        for module in modules
    ]
    votes = Counter(homes[0] for homes in places if len(homes) == 1)
    for homes in places:
        if len(homes) > 1:  # it goes where the others went, else to the outermost place
            votes[max(homes, key=lambda home: (votes[home], -len(home)))] += 1
    return [root for root, _ in votes.most_common()]


def one_spelling(text: str) -> str:
    """uv refuses a pyproject.toml that declares an extra under two spellings, such as ``a-b`` and
    ``a_b``, which a project does to keep an old name alive. The first one stays."""
    seen: set[str] = set()
    kept = []
    inside = drop = False
    for line in text.splitlines(keepends=True):
        if re.match(r"\s*\[+[^\[\],]+\]+\s*(#.*)?$", line):
            inside = bool(re.match(r"\s*\[\s*project\s*\.\s*optional-dependencies\s*\]", line))
            drop = False
        elif inside and (key := re.match(r"""\s*(["']?)([A-Za-z0-9._-]+)\1\s*=""", line)):
            drop = _normal(key[2]) in seen
            seen.add(_normal(key[2]))
        if not drop:
            kept.append(line)
    return "".join(kept)


def _declared(home: Path) -> dict[str, Any]:
    path = home / "pyproject.toml"
    return tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


class _Builder:
    def __init__(self, target: Path, source: Path, project: str, uv: Path) -> None:
        self.target, self.source, self.uv = target, source, uv
        self.cwd = str(PurePosixPath("/src", project))
        self.config = _declared(source / project)
        self.shared = _declared(source) if project else {}
        self.packaged = "build-system" in self.config or (source / project / "setup.py").is_file()
        self.python = str(target / "venv")
        self.which: tuple[str, ...] = ()  # the interpreter to take; uv's own choice by default
        self.crates = self._crates()
        self.rust = programs("rust") if self.crates else ([], [])

    def _crates(self) -> list[Path]:
        """The manifests of the Rust workspaces that belong to the project."""
        home = self.source / PurePosixPath(self.cwd).relative_to("/src")
        around = [up for up in home.parents if up.is_relative_to(self.source)]
        for name in ("Cargo.lock", "Cargo.toml"):
            found = [up for up in around if (up / name).is_file()]
            found += [path.parent for path in sorted(home.rglob(name))]
            if found:
                return [up / "Cargo.toml" for up in (found if name == "Cargo.lock" else found[:1])]
        return []

    def venv(self, place: str) -> None:
        shutil.rmtree(place, ignore_errors=True)
        self.run("venv", *self.which, place, network=True)

    def run(self, *args: str, network: bool, program: str = "/opt/uv") -> None:
        argv = [
            require_sandbox(), "--unshare-all", *(["--share-net"] if network else []),
            "--die-with-parent", "--new-session", "--clearenv", *system_mounts(),
            "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
            "--ro-bind", str(self.uv), "/opt/uv", "--bind", str(self.source), "/src",
            "--bind", str(self.target), str(self.target), "--chdir", self.cwd,
        ]
        # on Debian /usr/bin/cc is a link to a link in /etc
        for name in NETWORK_FILES if network else ("/etc/alternatives",):
            if Path(name).exists():
                argv += ["--ro-bind", str(Path(name).resolve()), name]
        folders, path = self.rust
        for folder in folders:
            argv += ["--ro-bind", str(folder), str(folder)]
        for key, value in {
            "PATH": ":".join([*map(str, path), "/usr/bin", "/bin"]),
            "HOME": "/tmp", "LANG": "C.UTF-8", "CARGO_HOME": str(self.target / "cargo"),
            "UV_CACHE_DIR": str(self.target / "cache"), "UV_NO_PROGRESS": "1",
            "UV_PYTHON_INSTALL_DIR": str(self.target / "python"), "UV_LINK_MODE": "copy",
            # the project's settings for its own developers, such as a pinned uv version
            "UV_NO_CONFIG": "1",
            **({} if network else {"UV_OFFLINE": "1", "CARGO_NET_OFFLINE": "true"}),
        }.items():
            argv += ["--setenv", key, value]
        step = f"{Path(program).name} {' '.join(args[:2])[:40]}".split("\n")[0]
        try:
            done = subprocess.run(
                [*argv, program, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                errors="replace", timeout=STEP_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired as exc:
            raise EnvironmentUnavailable(f"{step} took over {STEP_TIMEOUT_S} s") from exc
        if done.returncode != 0:
            tail = "\n".join((done.stdout + done.stderr).strip().splitlines()[-12:])
            raise EnvironmentUnavailable(f"{step} failed:\n{tail}")

    def install(self, python: str, *what: str) -> None:
        ready_made = ("--only-binary", ":all:", "--no-sources")
        self.run("pip", "install", "--python", python, *ready_made, *what, network=True)

    def wheel(self, progress: Callable[[str], None]) -> Path:
        """The Python of the system often cannot compile a module: its headers are a package of
        their own. A ready-made Python of the same version brings them along."""
        try:
            return self.build()
        except EnvironmentUnavailable as exc:
            if "Python.h" not in str(exc) or self.which:
                raise
        progress("this Python has no headers to compile with; taking a ready-made one")
        version = next(Path(self.python, "lib").glob("python3*")).name.removeprefix("python")
        self.which = ("--managed-python", "--python", version)
        self.venv(self.python)
        return self.build()

    def fetch(self) -> None:
        """The sources that the build needs from elsewhere. Without them it says what is missing."""
        if (self.source / ".gitmodules").is_file():
            with contextlib.suppress(EnvironmentUnavailable):
                self.run("-c", f"cd /src && {SUBMODULES}", network=True, program="sh")
        for manifest in self.crates:
            place = PurePosixPath("/src", manifest.relative_to(self.source).as_posix())
            with contextlib.suppress(EnvironmentUnavailable):
                self.run("fetch", "--manifest-path", str(place), network=True, program="cargo")

    def build(self) -> Path:
        system = self.config.get("build-system", {})
        requires = system.get("requires") or ["setuptools>=40.8.0"]
        build = str(self.target / "build-venv")
        self.venv(build)
        self.install(build, *(str(item) for item in requires))
        answer = self.target / "build-requires.json"
        backend = system.get("build-backend") or "setuptools.build_meta:__legacy__"
        self.run("-c", ASK_BACKEND, str(answer), str(backend), *system.get("backend-path", []),
                 network=False, program=f"{build}/bin/python")
        if more := json.loads(answer.read_text(encoding="utf-8")):
            self.install(build, *(str(item) for item in more))
        self.run("build", "--wheel", "--python", self.python, "--out-dir",
                 str(self.target / "wheel"), network=False)
        found = sorted((self.target / "wheel").glob("*.whl"))
        if len(found) != 1:
            raise EnvironmentUnavailable("the project's build made no single wheel")
        return found[0]

    def needs(self) -> list[list[str]]:
        """What the project declares for its developers, as arguments for an installation: all of
        it, because integrations are often named only there; what is for the tests; nothing."""
        # a monorepo often declares them once, at its root
        places = {"/src/pyproject.toml": self.shared, f"{self.cwd}/pyproject.toml": self.config}
        groups = [
            f"{path}:{name}" for path, config in places.items()
            for name in config.get("dependency-groups", {})
        ]
        few = [name for name in groups if re.search(r":(.*test.*|dev)$", name, re.IGNORECASE)]
        named = self.requirement_files(tools=not few)
        files = [part for name in named for part in ("-r", name)]
        whole, tests = (
            [*(part for name in some for part in ("--group", name)), *files]
            for some in (groups, few)
        )
        return [whole, *([tests] if tests not in (whole, []) else []), *([[]] if whole else [])]

    def install_project(self, wheel: Path | None, progress: Callable[[str], None]) -> None:
        """The project's dependencies, with all extras. A package without a ready-made wheel is
        left out, an extra that contradicts the rest as well, and at last the developers' needs."""
        listed = self.config.get("project", {})
        extras, graphics = _extras(wheel) if wheel else ([], [])
        needs = self.needs()
        skipped = self.target / "skipped.txt"
        skipped.write_text("\n".join(graphics), encoding="utf-8")
        if graphics:
            progress(f"needs a graphics processor, left out: {', '.join(graphics)}")
        while True:
            own = [f"{wheel}[{','.join(extras)}]" if extras else str(wheel)] if wheel else (
                ["-r", "pyproject.toml", "--all-extras"] if listed else []
            )
            try:
                return self.install(
                    self.python, "--excludes", str(skipped), "pytest", *own, *needs[0]
                )
            except EnvironmentUnavailable as exc:
                names = skipped.read_text(encoding="utf-8").split()
                missing = set(NO_WHEEL.findall(str(exc))) - {*names, "pytest"}
                clash = [name for name in extras if f"[{_normal(name)}]" in str(exc)]
                if missing:
                    progress(f"no ready-made wheel, left out: {', '.join(sorted(missing))}")
                    skipped.write_text("\n".join([*names, *sorted(missing)]), encoding="utf-8")
                elif clash and len(needs) < 3:
                    # one at a time, and what the tests need stays longest
                    extras.remove(out := min(reversed(clash), key=lambda name: "test" in name))
                    progress(f"left out, because it contradicts the rest: the extra {out}")
                elif needs[1:]:
                    of = "only the needs of the tests" if needs[1] else "no needs of developers"
                    progress(f"installing with {of}: {exc}")
                    del needs[0]
                else:
                    raise

    def working_pytest(self, wheel: Path | None, progress: Callable[[str], None]) -> None:
        """Old pins name a pytest that this Python cannot start. The newest one takes its place,
        and so do its plugins and its former helper ``py``."""
        start = ("-I", "-m", "pytest", "--version", "-c", "/dev/null")
        installed = {
            _normal(info.name.removesuffix(".dist-info").rsplit("-", 1)[0])
            for name in ("pytest*", "py-*")
            for info in Path(self.python, "lib").glob(f"python*/site-packages/{name}.dist-info")
        }
        if wheel and _normal(wheel.name.split("-")[0]) in installed:
            return  # the project under review is one of them
        try:
            self.run(*start, network=False, program=f"{self.python}/bin/python")
        except EnvironmentUnavailable:
            progress("the project's pytest does not start on this Python; installing the newest")
            self.install(self.python, "--upgrade", *sorted({*installed, "pytest"}))

    def compile_packages(self) -> None:
        """A replay sees the packages read-only and starts from nothing, so it would compile each
        module it imports again. Files that cannot be compiled, such as templates, stay as they
        are, and so do the packages' own tests, which are rarely imported."""
        packages = next(Path(self.python, "lib").glob("python*/site-packages"))
        quiet = ("-I", "-m", "compileall", "-qq", "-j", "0", "-x", "site-packages/.*/tests?/")
        with contextlib.suppress(EnvironmentUnavailable):
            self.run(*quiet, str(packages), network=False, program=f"{self.python}/bin/python")

    def requirement_files(self, tools: bool = False) -> list[str]:
        home = Path(self.source, self.cwd.removeprefix("/src").lstrip("/"))
        named = [
            path.relative_to(home).as_posix() for pattern in REQUIREMENTS
            for path in sorted(home.glob(pattern)) if path.is_file()
        ]
        chosen = [name for name in named if "test" in name.lower()] or [
            name for name in named if "dev" in PurePosixPath(name).stem.lower()
        ]
        if tools and not chosen and (listed := _tool_needs(home, self.config)):
            (home / "tool-needs.txt").write_text("\n".join(listed) + "\n", encoding="utf-8")
            chosen = ["tool-needs.txt"]
        if not self.packaged or not chosen:
            chosen += [name for name in named if PurePosixPath(name).stem == "requirements"]
        for name in chosen:
            # the project itself is there already
            lines = (home / name).read_text(encoding="utf-8", errors="replace").splitlines()
            kept = [line for line in lines if not re.match(r"\s*(-e|--editable|\.)", line)]
            (home / name).write_text("\n".join(kept) + "\n", encoding="utf-8")
        return list(dict.fromkeys(chosen))


def _tool_needs(home: Path, config: dict[str, Any]) -> list[str]:
    """What tox, hatch or poetry installs for the tests, as far as pip can read it."""
    tox = configparser.RawConfigParser(strict=False)
    with contextlib.suppress(configparser.Error, UnicodeDecodeError):
        tox.read(home / "tox.ini", encoding="utf-8")
    needs, sections = [], ["testenv"]
    for section in sections:
        for line in tox.get(section, "deps", fallback="").splitlines():
            line = re.sub(r"(^|\s)#.*", "", line).strip()
            if other := re.fullmatch(r"\{\[(.+)\]deps\}", line):
                sections += [other[1]] * (other[1] not in sections)
            # without what holds only for one version
            elif not re.match(r"[^\s:]*\d[^\s:]*: |[^\s:]+: .*==", line):
                needs.append(re.sub(r"^[\w{},!-]+: *", "", line))
    tool = config.get("tool", {})
    for name, place in tool.get("hatch", {}).get("envs", {}).items():
        if re.search("test|dev|default", name):
            needs += [*place.get("dependencies", []), *place.get("extra-dependencies", [])]
    poetry = tool.get("poetry", {})
    groups = {name: of.get("dependencies", {}) for name, of in poetry.get("group", {}).items()}
    for name, listed in {"dev": poetry.get("dev-dependencies", {}), **groups}.items():
        for package, of in listed.items() if re.search("test|dev", name) else ():
            extras = of.get("extras", []) if isinstance(of, dict) else []
            if not isinstance(of, dict) or "version" in of:
                needs.append(f"{package}[{','.join(extras)}]" if extras else package)
    return [need for need in needs if re.match(r"[A-Za-z][^:{]*$", need)]


def _extras(wheel: Path) -> tuple[list[str], list[str]]:
    """The extras to install and the packages in them that need a graphics processor. An extra
    that mainly pins what the project needs anyway is for a test of the oldest versions."""
    with zipfile.ZipFile(wheel) as archive:
        name = next(n for n in archive.namelist() if n.endswith(".dist-info/METADATA"))
        head = archive.read(name).decode("utf-8", errors="replace").partition("\n\n")[0]
    needs = re.findall(r"^Requires-Dist: *([\w.-]+)([^;\n]*)(.*)$", head, re.MULTILINE)
    own = {_normal(name) for name, _, marker in needs if "extra" not in marker}

    def oldest(extra: str) -> bool:
        of = [(_normal(name), wanted) for name, wanted, marker in needs
              if re.search(rf"""extra *== *['"]{re.escape(extra)}['"]""", marker)]
        return 2 * sum(name in own and "==" in wanted for name, wanted in of) > len(of)

    extras = re.findall(r"^Provides-Extra: *(\S+)", head, re.MULTILINE)
    graphics = {name for name, *_ in needs if GRAPHICS.search(name)}
    return [extra for extra in extras if not oldest(extra)], sorted(graphics)


def _normal(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _own_projects(source: Path, tracked: Sequence[str]) -> dict[str, str]:
    """The names of all projects that live in the repository, and their directories."""
    found = {}
    for path in tracked:
        if PurePosixPath(path).name == "pyproject.toml":
            try:
                config = tomllib.loads((source / path).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue  # such as a fixture of the project's own tests
            if name := _normal(str(config.get("project", {}).get("name", ""))):
                found[name] = str(PurePosixPath(path).parent)
    return found


def _separate(
    target: Path, source: Path, wheel: Path | None, tracked: Sequence[str]
) -> tuple[list[str], list[str]]:
    """Take the repository's modules out of the installed packages. Files that only a build makes
    (compiled modules, version files) are kept aside for both trees. Returns the import roots, and
    the directories of the compiled siblings: these stay as they were released, because the Python
    files of the tree may need a newer build."""
    packages = next((target / "venv" / "lib").glob("python*/site-packages"))
    built = _normal(wheel.name.split("-")[0]) if wheel else ""
    projects = _own_projects(source, tracked)
    known = set(tracked)
    roots: list[str] = []
    released = []
    for info in sorted(packages.glob("*.dist-info"), key=lambda p: _normal(p.name) != built):
        name = _normal(info.name.removesuffix(".dist-info").rsplit("-", 1)[0])
        if name not in {*projects, built} or not (info / "RECORD").is_file():
            continue
        lines = (info / "RECORD").read_text(encoding="utf-8").splitlines()
        own = [
            path for line in lines if (path := line.rsplit(",", 2)[0].strip('"'))
            and not {"..", "__pycache__", "/"} & set(PurePosixPath(path).parts)
            and not PurePosixPath(path).parts[0].endswith((".dist-info", ".data"))
        ]
        if name != built and any(path.endswith(".so") for path in own):
            released.append(projects[name])
            continue
        modules = [path for path in own if path.endswith(".py")]
        found = import_roots(tracked, modules)
        if not found:
            if name == built and modules:
                raise EnvironmentUnavailable("cannot tell where the project's modules are")
            continue  # a project that only names its parts, or another one of the same name
        for path in own:
            installed = packages / path
            if not installed.is_file():
                continue
            # next to the package it belongs to, wherever that is in the tree
            top = PurePosixPath(path).parts[0]
            home = next(
                (r for r in found if any(k.startswith(str(PurePosixPath(r, top))) for k in known)),
                found[0],
            )
            # a sibling comes from its last release, so only what no tree can hold is taken from it
            made = name == built or installed.name in VERSION_FILES
            if made and not any(str(PurePosixPath(r, path)) in known for r in found):
                kept = target / "generated" / home / path
                kept.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(installed, kept)
            installed.unlink()
        roots += [root for root in found if root not in roots]
    if wheel and not roots:
        raise EnvironmentUnavailable("cannot tell where the project's modules are")
    return roots, released


def _compiled(python: Interpreter) -> bool:
    return any(Path(python.generated or "/dev/null").rglob("*.so"))


def _compared(python: Interpreter, released: Sequence[str], changed: Sequence[str]) -> Interpreter:
    """Both trees run the last release of a compiled sibling, and the compiled modules of head if
    base could not be built. A change to their sources then stays unseen."""
    same = python.before is None and _compiled(python)
    unseen = [
        name for name in changed if (same and name.endswith(COMPILED))
        or any(PurePosixPath(name).is_relative_to(home) for home in released)
    ]
    if not unseen:
        return python
    gap = f"changes to compiled packages were not compared: {', '.join(unseen[:5])}"
    return replace(python, gaps=[*python.gaps, gap])


def prepare(
    repo: Path, base_sha: str, head_sha: str, progress: Callable[[str], None] = lambda _: None
) -> Interpreter:
    """An interpreter for the project changed at ``head_sha``. Base runs with the same packages,
    and with modules that were compiled from its own sources."""
    tracked = _git(repo, "ls-tree", "-r", "--name-only", head_sha).splitlines()
    changed = _git(repo, "diff", "--name-only", base_sha, head_sha).splitlines()
    project = project_dir(tracked, changed)
    python, released = _environment(repo, head_sha, project, progress)
    if _compiled(python) and any(name.endswith(COMPILED) for name in changed):
        try:
            older, _ = _environment(repo, base_sha, project, progress)
            python = replace(python, before=older.generated)
        except EnvironmentUnavailable as exc:
            progress(f"the code before the change could not be built: {exc}")
    return _compared(python, released, changed)


def _environment(
    repo: Path, sha: str, project: str, progress: Callable[[str], None]
) -> tuple[Interpreter, list[str]]:
    """The environment of ``sha``, built once per set of declarations and compiled sources, and
    the directories of the projects in it that stay as they were released."""
    program = shutil.which("uv")
    if program is None:
        raise EnvironmentUnavailable("no interpreter for this project: install uv or give --python")
    listing = [line.split("\t", 1) for line in _git(repo, "ls-tree", "-r", sha).splitlines()]
    tracked = [path for _, path in listing]
    inputs = [
        f"{blob} {path}" for blob, path in listing
        if DECLARATIONS.fullmatch(path) or path.endswith(COMPILED)
    ]
    key = hashlib.sha256("\n".join(["v7", project, *inputs]).encode()).hexdigest()[:16]
    target = repo / ".attest" / "environments" / key
    ready = target / "ready.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target.with_name(f"{key}.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # another review of this project may be building the same
        if not ready.is_file():
            _install(repo, sha, project, tracked, target, Path(program).resolve(), progress)
    values = json.loads(ready.read_text(encoding="utf-8"))
    return Interpreter(**values["python"]), values["released"]


def _install(
    repo: Path, sha: str, project: str, tracked: Sequence[str], target: Path, uv: Path,
    progress: Callable[[str], None],
) -> None:
    """Build the environment in ``target``; ``ready.json`` appears last."""
    progress(f"installing the dependencies of {project or 'the project'}")
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="source-", dir=target) as scratch:
        source = Path(scratch) / "src"
        export_repository(repo, sha, source)
        for path in {source / project / "pyproject.toml", source / "pyproject.toml"}:
            if path.is_file():
                text = path.read_text(encoding="utf-8")
                if (cleaned := one_spelling(text)) != text:
                    path.write_text(cleaned, encoding="utf-8")
        builder = _Builder(target, source, project, uv)
        builder.venv(builder.python)
        wheel, gaps = None, []
        if builder.packaged:
            try:
                builder.fetch()
                wheel = builder.wheel(progress)
            except EnvironmentUnavailable as exc:
                if "dependencies" not in builder.config.get("project", {}):
                    raise
                progress(f"continuing without a build of the project: {exc}")
                gaps.append("the project's build failed, so nothing that it makes can be run")
        builder.install_project(wheel, progress)
        builder.working_pytest(wheel, progress)
        roots, released = _separate(target, source, wheel, tracked)
        progress("compiling the installed packages")
        builder.compile_packages()
        if wheel is None:
            own = [str(PurePosixPath(project, "src")), project]
            roots = [*own, *(root for root in roots if root not in own)]
    for waste in ("cache", "cargo", "build-venv", "wheel"):
        shutil.rmtree(target / waste, ignore_errors=True)
    found = Interpreter.inspect(str(target / "venv" / "bin" / "python"))
    made = target / "generated"
    python = replace(
        found, roots=roots, generated=str(made) if made.is_dir() else "", gaps=gaps
    )
    values = {"python": asdict(python), "released": released}
    (target / "ready.json").write_text(json.dumps(values, indent=1), encoding="utf-8")
