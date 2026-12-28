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
from functools import reduce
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
    login_target: str  # where the program expects its login file; empty if it does not get it
    argv: tuple[str, ...]
    login_env: str = ""  # then: the variable that carries the short-lived token alone
    login_token: tuple[str, ...] = ()
    login_expiry: tuple[str, ...] = ()  # milliseconds since the epoch
    env: tuple[tuple[str, str], ...] = ()

    @property
    def label(self) -> str:
        return f"{self.name}:{self.model}:{self.effort}"

    def _token(self, needed_s: float) -> str:
        """The token of the login file. The program cannot renew it, so it must outlast the run."""
        try:
            data = json.loads(self.login.read_text(encoding="utf-8"))
            token, expiry = (
                reduce(lambda part, key: part[key], path, data)
                for path in (self.login_token, self.login_expiry)
            )
            left = float(expiry) / 1000 - time.time()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise AgentUnavailable(f"cannot read the login of {self.name}") from exc
        if left < needed_s:
            raise AgentUnavailable(
                f"the login of {self.name} is valid for {max(left, 0) / 60:.0f} more min, the time "
                f"limit is {needed_s / 60:.0f} min; use the program once to renew it"
            )
        return str(token)

    def environment(self, needed_s: float) -> dict[str, str]:
        """Everything the program sees. A token goes here: a command line is visible to others."""
        values = {"HOME": HOME, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", **dict(self.env)}
        return values | ({self.login_env: self._token(needed_s)} if self.login_env else {})

    def command(
        self, workspace: Path, prompt: str, reads: Mapping[str, Path], queue: Path
    ) -> list[str]:
        values = {"{model}": self.model, "{effort}": self.effort, "{prompt}": prompt}
        inside = "/opt/agent" / self.program.relative_to(self.program_root)
        argv = [
            require_sandbox(), "--unshare-user", "--unshare-pid", "--unshare-ipc", "--unshare-uts",
            "--die-with-parent", "--new-session", *system_mounts(),
            "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/home",
            "--dir", str(Path(HOME, self.login_target).parent) if self.login_target else HOME,
        ]
        if self.login_target:
            # writable, because the program renews its own login in place
            argv += ["--bind", str(self.login), str(Path(HOME, self.login_target))]
        for name in HOST_FILES:
            if Path(name).exists():
                argv += ["--ro-bind", str(Path(name).resolve()), name]
        return [
            *argv,
            "--ro-bind", str(self.program_root), "/opt/agent",
            "--bind", str(workspace), WORK, "--chdir", WORK,
            # a mount point, so the agent cannot swap the directory for a link to another one
            "--bind", str(queue), f"{WORK}/{QUEUE_DIR}",
            *(part for at, path in reads.items() for part in ("--ro-bind", str(path), at)),
            str(inside), *(values.get(part, part) for part in self.argv),
        ]

    def run(
        self, workspace: Path, prompt: str, reads: Mapping[str, Path], queue: Path, log: Path,
        timeout_s: float,
    ) -> AgentRun:
        """One uninterrupted session. The transcript stays on this machine, next to the result."""
        started = time.monotonic()
        timed_out = False
        try:
            environment = self.environment(timeout_s)
        except AgentUnavailable as exc:
            return AgentRun(1, 0.0, {}, error=str(exc))
        with log.open("wb") as sink:
            process = subprocess.Popen(
                self.command(workspace, prompt, reads, queue), env=environment,
                stdin=subprocess.DEVNULL, stdout=sink, stderr=subprocess.STDOUT,
                start_new_session=True,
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
        elif event.get("type") == "result" and event.get("is_error"):
            error = str(event.get("result") or event.get("subtype", ""))[:500]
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
        login=login, login_target=preset.get("login_target", ""), argv=tuple(preset["argv"]),
        login_env=preset.get("login_env", ""), login_token=tuple(preset.get("login_token", ())),
        login_expiry=tuple(preset.get("login_expiry", ())),
        env=tuple(preset.get("env", {}).items()),
    )
