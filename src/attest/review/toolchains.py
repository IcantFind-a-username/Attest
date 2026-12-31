"""What it takes to run the code of a change, whatever languages its projects are written in.

The table in ``data/toolchains.toml`` says, per language, which programs run its scripts and how
its dependencies are fetched and built. A project that no row covers is prepared by a command of
the operator, or runs with what the machine has.
"""

from __future__ import annotations

import fnmatch
import re
import shutil
import subprocess
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path, PurePosixPath
from typing import Any

from attest.review.parts import is_code


@dataclass(frozen=True)
class Step:
    """One command that prepares a tree. Code of the change never has a network, except in the
    operator's own command."""

    where: str  # the project's directory in the tree; "" is the root
    label: str
    command: str
    network: bool
    base_only: bool = False  # it runs the project's own code, which on base is merged code
    keep: str = ""  # a folder that head's build starts from as base's build left it

    @property
    def project(self) -> str:
        return self.label.rpartition(": ")[0] or self.label


@dataclass(frozen=True)
class Toolchains:
    python: bool = True  # whether the change has a Python project
    runs: dict[str, str] = field(default_factory=dict)  # a script's ending, and its program
    versions: Sequence[str] = ()  # what the installed programs say about themselves
    folders: Sequence[str] = ()  # where the programs live, if not among the system's own
    path: Sequence[str] = ()
    steps: Sequence[Step] = ()
    gaps: Sequence[str] = ()  # why some of the change's code cannot be run

    def of(self, side: str) -> list[Step]:
        return [step for step in self.steps if side == "base" or not step.base_only]


def _table() -> dict[str, Any]:
    """One row per language, and the endings that hold no program under ``plain``."""
    with resources.files("attest.data").joinpath("toolchains.toml").open("rb") as handle:
        return tomllib.load(handle)


def _above(path: str) -> list[str]:
    """The directories above a file, the nearest first; "" is the root."""
    return ["" if str(up) == "." else str(up) for up in PurePosixPath(path).parents]


def _folders(tracked: Sequence[str]) -> dict[str, list[str]]:
    """The names of the files in each directory."""
    names: dict[str, list[str]] = {}
    for path in tracked:
        names.setdefault(_above(path)[0], []).append(PurePosixPath(path).name)
    return names


def _home(path: str, kind: dict[str, Any], names: dict[str, list[str]]) -> str | None:
    """The directory above ``path`` that holds the marker of this kind of project."""
    homes = [up for up in _above(path) if fnmatch.filter(names.get(up, ()), kind["marker"])]
    return homes[-1 if kind.get("outermost") else 0] if homes else None


def _markers(row: dict[str, Any]) -> list[str]:
    return [*row.get("markers", ()), *(kind["marker"] for kind in row.get("projects", ()))]


def _parts(home: str, kind: dict[str, Any], changed: Sequence[str],
           names: dict[str, list[str]]) -> str:
    """A line of shell that tells the commands which parts of a project changed. Large projects
    have hundreds, and the build tools can be asked for some of them and what these need."""
    if "module" not in kind:
        return ""
    near = {_home(path, {"marker": kind["module"]}, names) for path in changed}
    below = [str(PurePosixPath(place).relative_to(home)) for place in near
             if place is not None and PurePosixPath(place).is_relative_to(home)]
    if not below or any(re.fullmatch(r"[\w./+@-]+", place) is None for place in below):
        return "MODULES=\n"
    parts = " ".join(f"./{place}" if place != "." else "." for place in sorted(below))
    # a part may be missing on one side
    return f"MODULES=$(ls -d {parts} 2> /dev/null | tr '\\n' ' ') || true\n"


def languages(tracked: Sequence[str], changed: Sequence[str]) -> list[str]:
    """The languages of the changed files. When none is known, for example because only a template
    or a C source changed, those of the projects around them."""
    table, names = _table(), _folders(tracked)
    del table["plain"]

    direct = [
        name for name, row in table.items() if any(
            PurePosixPath(path).suffix in row["files"]
            or any(fnmatch.fnmatchcase(PurePosixPath(path).name, mark) for mark in _markers(row))
            for path in changed
        )
    ]
    around = [
        name for name, row in table.items() if any(
            _home(path, {"marker": marker}, names) is not None
            for path in changed for marker in _markers(row)
        )
    ]
    # an extension is run through the project that loads it
    hosts = {host for name in direct for host in table[name].get("within", ())} & set(around)
    return [name for name in table if name in direct or name in hosts] if direct else around


def _installed(row: dict[str, Any]) -> tuple[list[Path], list[Path], list[str]]:
    """The folders to show, the folders for PATH, and the versions of a language's programs."""
    folders: list[Path] = []
    path: list[Path] = []
    versions: list[str] = []
    home = Path.home()
    names = list(row.get("tools", ()))
    if (ask := row.get("root")) and shutil.which(ask[0]):
        # from the root directory: a file of the reviewed project could name another toolchain
        done = subprocess.run(ask, cwd="/", capture_output=True, text=True, timeout=60)
        if done.returncode == 0:
            root = Path(done.stdout.strip())
            names = [str(root / "bin" / name) for name in names]
    for name in names:
        found = shutil.which(name)
        if found is None:
            continue
        program = Path(found).resolve()
        if not versions:
            versions.append(_version(program))
        root = program.parent.parent
        if program.is_relative_to("/usr") or root in folders:
            continue
        # a program that lies among the operator's own files is shown alone
        alone = program.parent.name != "bin" or home.is_relative_to(root) or root.parent == home
        beside = [program.parent / name for name in row.get("beside", ())]
        folders += [program, *filter(Path.exists, beside)] if alone else [root]
        path.append(program.parent)
    if versions and "settings" in row:
        folders += sorted(Path("/etc").glob(row["settings"]))
    return folders, path, versions


def programs(language: str) -> tuple[list[Path], list[Path]]:
    """The folders that a language's programs need, and those of them for PATH."""
    folders, path, _ = _installed(_table()[language])
    return folders, path


# copies files and runs nothing of them
SUBMODULES = "git submodule --quiet update --init --recursive --depth 1"


def _version(program: Path) -> str:
    for argument in ("--version", "version"):
        try:
            done = subprocess.run(
                [str(program), argument], cwd="/", capture_output=True, text=True, timeout=60
            )
        except (OSError, subprocess.TimeoutExpired):
            break
        if done.returncode == 0 and done.stdout.strip():
            line = done.stdout.strip().splitlines()[0]
            return line if program.name in line else f"{program.name} {line}"
    return program.name


def plan(tracked: Sequence[str], changed: Sequence[str], setup: str = "") -> Toolchains:
    """The programs and the steps for the projects that ``changed`` belongs to."""
    table, names = _table(), _folders(tracked)
    known = {*table.pop("plain"), *(ending for row in table.values() for ending in row["files"])}
    strange = {PurePosixPath(path).suffix for path in changed if is_code(path)} - known
    wanted = languages(tracked, changed)
    runs: dict[str, str] = {}
    folders: dict[str, None] = {}
    path: dict[str, None] = {}
    versions: list[str] = []
    steps: list[Step] = []
    gaps: list[str] = []
    if ".gitmodules" in tracked:
        steps.append(Step("", "the submodules", SUBMODULES, network=True))
    for name, row in table.items():
        shown, places, told = _installed(row)
        folders |= dict.fromkeys(map(str, shown))
        path |= dict.fromkeys(map(str, places))
        versions += told
        runs |= {
            ending: program for ending, program in row.get("runs", {}).items()
            if shutil.which(program)
        }
        if name not in wanted or not row.get("tools"):
            continue
        if not told:
            gaps.append(f"{row['tools'][0]} is not installed, so the {name} code was not run")
            continue
        hosts = any(host in wanted for host in row.get("within", ()))
        homes: dict[str, dict[str, Any]] = {}
        for changed_file in changed:
            for kind in row.get("projects", ()):
                home = _home(changed_file, kind, names)
                if home is None or any(
                    fnmatch.filter(names[home], mark) for other in kind.get("alone", ())
                    if other in wanted for mark in _markers(table[other])
                ):
                    continue
                homes.setdefault(home, kind)
                break
        own = any(PurePosixPath(path).suffix in row["files"] for path in changed)
        if not homes and "within" in row and own and not hosts and not setup:
            gaps.append(
                f"Attest found no build file for the changed {name} code, so it was not built"
            )
        for home, kind in sorted(homes.items()):
            label = f"{name} project {home or 'at the root'}"
            parts = _parts(home, kind, changed, names)
            steps += [
                Step(home, f"{label}: {part}", parts + kind[part].strip(), part != "build",
                     base_only=part == "resolve", keep=kind.get("keep", "") * (part == "build"))
                for part in ("fetch", "resolve", "build") if part in kind
            ]
    if setup:
        steps.append(Step("", "the setup command", setup, network=True))
    elif strange:
        gaps.append(
            f"Attest does not prepare projects with {', '.join(sorted(strange))} files, so their "
            "code ran with the programs of this machine only, if at all"
        )
    return Toolchains(
        "python" in wanted, runs, versions, tuple(folders), tuple(path), steps, gaps
    )
