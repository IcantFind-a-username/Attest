"""Drive a command-line agent that is already logged in on this machine.

The agent sees the system libraries, its own program and login, and one workspace. It never sees
the reviewed repository, its history, or anything else in the operator's home directory.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import reduce
from importlib import resources
from pathlib import Path
from typing import Any

from attest.review.sandbox import NETWORK_FILES, QUEUE_DIR, require_sandbox, system_mounts

HOME = "/home/agent"
WORK = "/work"
RENEWABLE_S = 240  # a program renews its own login only when that is about to run out
USUAL_S = 600  # most sessions are over by then; the few whose token runs out start again
RENEWAL = threading.Lock()  # one use is enough for all sessions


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
    renew: tuple[str, ...] = ()  # a use of the program that costs next to nothing
    env: tuple[tuple[str, str], ...] = ()

    @property
    def label(self) -> str:
        return f"{self.name}:{self.model}:{self.effort}"

    def _token(self) -> tuple[str, float]:
        """The token of the login file, and for how many more seconds it is valid."""
        try:
            data = json.loads(self.login.read_text(encoding="utf-8"))
            token, expiry = (
                reduce(lambda part, key: part[key], path, data)
                for path in (self.login_token, self.login_expiry)
            )
            return str(token), float(expiry) / 1000 - time.time()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise AgentUnavailable(f"cannot read the login of {self.name}") from exc

    def await_login(self, needed_s: float, progress: Callable[[str], None]) -> None:
        """A session cannot renew the token it got. When that ends sooner than ``needed_s``, wait
        until the program can renew its login, and use it once, outside and without any task."""
        if not self.login_env:
            return
        with RENEWAL:
            uses, told = 0, False
            while (left := self._token()[1]) < needed_s:
                if not told:
                    told = True
                    progress(f"the login of {self.name} ends in {max(left, 0) / 60:.0f} min; "
                             "waiting until it can be renewed")
                if left > RENEWABLE_S:
                    time.sleep(min(30.0, left - RENEWABLE_S))
                    continue
                if not self.renew or uses == 10:
                    raise AgentUnavailable(
                        f"the login of {self.name} ran out and was not renewed; log in again"
                    )
                if uses:
                    time.sleep(30)
                uses += 1
                with tempfile.TemporaryDirectory() as empty, contextlib.suppress(
                    subprocess.TimeoutExpired
                ):
                    subprocess.run(
                        [str(self.program), *self.renew], cwd=empty, stdin=subprocess.DEVNULL,
                        capture_output=True, timeout=120,
                    )

    def environment(self) -> dict[str, str]:
        """Everything the program sees. A token goes here: a command line is visible to others."""
        values = {"HOME": HOME, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", **dict(self.env)}
        return values | ({self.login_env: self._token()[0]} if self.login_env else {})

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
        for name in NETWORK_FILES:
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
        timeout_s: float, progress: Callable[[str], None] = lambda _: None,
        extra: Callable[[], float] = lambda: 0.0,
    ) -> AgentRun:
        """One session, and once more when it failed because the token that it got ran out or was
        revoked by a renewal elsewhere. ``extra`` is asked again and again how many seconds the
        session gets on top."""
        try:
            for _ in range(2):
                self.await_login(min(timeout_s, USUAL_S), progress)
                environment = self.environment()
                ended = self._session(
                    environment, self.command(workspace, prompt, reads, queue), log,
                    lambda: timeout_s + extra(),
                )
                if not ended.exit_code or ended.timed_out:
                    break
                if environment != self.environment():
                    progress(f"the login of {self.name} was renewed elsewhere during a session")
                elif self.login_env and self._token()[1] < 60:
                    progress(f"the login of {self.name} ran out during a session")
                else:
                    break
            return ended
        except AgentUnavailable as exc:
            return AgentRun(1, 0.0, {}, error=str(exc))

    def _session(
        self, environment: dict[str, str], command: list[str], log: Path,
        limit_s: Callable[[], float],
    ) -> AgentRun:
        """One uninterrupted session. The transcript stays on this machine, next to the result."""
        started = time.monotonic()
        timed_out = False
        with log.open("wb") as sink:
            process = subprocess.Popen(
                command, env=environment, stdin=subprocess.DEVNULL, stdout=sink,
                stderr=subprocess.STDOUT, start_new_session=True,
            )
            try:
                while process.poll() is None and not timed_out:
                    timed_out = time.monotonic() - started > limit_s()
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        process.wait(timeout=0 if timed_out else 0.5)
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
    """The agents that take ``role`` ("finders") when the operator names none."""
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
        login_expiry=tuple(preset.get("login_expiry", ())), renew=tuple(preset.get("renew", ())),
        env=tuple(preset.get("env", {}).items()),
    )
