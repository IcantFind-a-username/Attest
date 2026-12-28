"""Drive a command-line agent that is already logged in on this machine.

The agent sees the system libraries, its own program and login, and one workspace. It never sees
the reviewed repository, its history, or anything else in the operator's home directory.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

from attest.review.sandbox import QUEUE_DIR, require_sandbox, system_mounts

HOME = "/home/agent"
WORK = "/work"
HOST_FILES = (
    "/etc/ssl", "/etc/ca-certificates", "/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf",
    "/etc/passwd", "/etc/group",
)


class AgentUnavailable(RuntimeError):
    """The named agent is not installed, not logged in, or not described."""


@dataclass(frozen=True)
class AgentRun:
    exit_code: int
    elapsed_s: float
    tokens: dict[str, int]
    timed_out: bool = False
    error: str = ""  # the last error the program itself reported


@dataclass(frozen=True)
class Agent:
    name: str
    program: Path
    program_root: Path
    model: str
    effort: str
    login: Path
    login_target: str
    argv: tuple[str, ...]

    @property
    def label(self) -> str:
        return f"{self.name}:{self.model}:{self.effort}"

    def command(
        self, workspace: Path, prompt: str, reads: Mapping[str, Path], queue: Path
    ) -> list[str]:
        values = {"{model}": self.model, "{effort}": self.effort, "{prompt}": prompt}
        inside = "/opt/agent" / self.program.relative_to(self.program_root)
        argv = [
            require_sandbox(), "--unshare-user", "--unshare-pid", "--unshare-ipc", "--unshare-uts",
            "--die-with-parent", "--new-session", "--clearenv", *system_mounts(),
            "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/home",
            "--dir", str(Path(HOME, self.login_target).parent),
        ]
        for name in HOST_FILES:
            if Path(name).exists():
                argv += ["--ro-bind", str(Path(name).resolve()), name]
        return [
            *argv,
            # writable, because the program renews its own login in place
            "--bind", str(self.login), str(Path(HOME, self.login_target)),
            "--ro-bind", str(self.program_root), "/opt/agent",
            "--bind", str(workspace), WORK, "--chdir", WORK,
            # a mount point, so the agent cannot swap the directory for a link to another one
            "--bind", str(queue), f"{WORK}/{QUEUE_DIR}",
            *(part for at, path in reads.items() for part in ("--ro-bind", str(path), at)),
            "--setenv", "HOME", HOME, "--setenv", "PATH", "/usr/bin:/bin",
            "--setenv", "LANG", "C.UTF-8",
            str(inside), *(values.get(part, part) for part in self.argv),
        ]

    def run(
        self, workspace: Path, prompt: str, reads: Mapping[str, Path], queue: Path, log: Path,
        timeout_s: float,
    ) -> AgentRun:
        """One uninterrupted session. The transcript stays on this machine, next to the result."""
        started = time.monotonic()
        timed_out = False
        with log.open("wb") as sink:
            process = subprocess.Popen(
                self.command(workspace, prompt, reads, queue), stdin=subprocess.DEVNULL,
                stdout=sink, stderr=subprocess.STDOUT, start_new_session=True,
            )
            try:
                process.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                timed_out = True
            finally:
                process.kill()
                code = process.wait()
        tokens, error = _read_transcript(log)
        return AgentRun(code, time.monotonic() - started, tokens, timed_out, error)


def _read_transcript(log: Path) -> tuple[dict[str, int], str]:
    """The last token counts and the last error in a JSON-lines transcript."""
    tokens: dict[str, int] = {}
    error = ""
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if isinstance(usage := event.get("usage"), dict):
            tokens = {key: value for key, value in usage.items() if type(value) is int}
        if event.get("type") == "error":
            error = str(event.get("message", ""))[:500]
    return tokens, error


def _presets() -> dict[str, Any]:
    with resources.files("attest.data").joinpath("agents.toml").open("rb") as handle:
        return tomllib.load(handle)


def default_roles(role: str) -> list[str]:
    """The agents that take ``role`` ("finders" or "judges") when the operator names none."""
    return [str(spec) for spec in _presets()["roles"][role]]


def load_agent(spec: str) -> Agent:
    """``name[:model[:effort]]``; empty parts take the preset's value."""
    presets = _presets()
    name, model, effort = [*spec.split(":"), "", ""][:3]
    preset = presets["agents"].get(name)
    if preset is None:
        raise AgentUnavailable(f"unknown agent {name!r}; known: {sorted(presets['agents'])}")
    places = [shutil.which(preset["program"]), *map(os.path.expanduser, preset["search"])]
    program = next((Path(p).resolve() for p in places if p and Path(p).exists()), None)
    if program is None:
        raise AgentUnavailable(f"{name} is not installed on this machine")
    login = Path(preset["login"]).expanduser()
    if not login.is_file():
        raise AgentUnavailable(f"{name} is not logged in on this machine")
    return Agent(
        name=name, program=program,
        program_root=program.parents[preset["program_root_levels"] - 1],
        model=model or preset["model"], effort=effort or preset["effort"],
        login=login, login_target=preset["login_target"], argv=tuple(preset["argv"]),
    )
