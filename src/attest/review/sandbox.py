"""Run scripts and project tests against one of two exported trees, without network or secrets.

The model never executes project code itself. It drops a request in its workspace; the broker in
this process copies the script out of the request and runs it in a fresh namespace that holds the
system libraries, the named interpreter's packages and a throw-away copy of the tree.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import stat
import subprocess
import tarfile
import tempfile
import threading
import time
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

SIDES = ("base", "head")
RUN_TIMEOUT_S = 180
MEMORY_KIB = 6 * 1024 * 1024
MAX_SCRIPT_BYTES = 200_000
MAX_OUTPUT_CHARS = 20_000
QUEUE_DIR = ".queue"
CLIENT_NAME = "run.py"
# what a program needs from /etc to reach the network
NETWORK_FILES = (
    "/etc/ssl", "/etc/ca-certificates", "/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf",
    "/etc/passwd", "/etc/group",
)

# The client only needs the standard library, and it is the one path from the agent's shell to
# project code. It carries the script's text, so no path crosses the namespace boundary.
CLIENT = '''\
"""usage: python3 run.py base|head SCRIPT.py | python3 run.py base|head pytest ARGS..."""
import json, os, pathlib, sys, time, uuid
if len(sys.argv) < 3 or sys.argv[1] not in ("base", "head"):
    sys.exit(__doc__)
request = {"side": sys.argv[1]}
if sys.argv[2] == "pytest":
    request["pytest"] = sys.argv[3:]
else:
    request["script"] = pathlib.Path(sys.argv[2]).read_text(encoding="utf-8")
queue = pathlib.Path(__file__).resolve().parent / ".queue"
name = uuid.uuid4().hex
part = queue / (name + ".part")
part.write_text(json.dumps(request), encoding="utf-8")
os.replace(part, queue / (name + ".request"))
answer = queue / (name + ".answer")
deadline = time.monotonic() + 900
while not answer.exists():
    if time.monotonic() > deadline:
        sys.exit("no answer from the runner")
    time.sleep(0.1)
result = json.loads(answer.read_text(encoding="utf-8"))
answer.unlink()
sys.stdout.write(result["output"])
print("\\n[exit " + str(result["exit"]) + "]")
sys.exit(result["exit"] if 0 <= result["exit"] < 256 else 1)
'''


class SandboxUnavailable(RuntimeError):
    """This host cannot run project code in isolation, so nothing is run."""


@dataclass(frozen=True)
class RunResult:
    exit_code: int
    output: str
    timed_out: bool = False


def require_sandbox() -> str:
    program = shutil.which("bwrap")
    if program is None:
        raise SandboxUnavailable("bwrap is not installed; project code is never run without it")
    return program


def system_mounts() -> list[str]:
    """The system libraries, read-only, without the distribution's own Python packages."""
    argv = ["--ro-bind", "/usr", "/usr"]
    for name in ("bin", "sbin", "lib", "lib64"):
        path = Path("/") / name
        if path.is_symlink():
            argv += ["--symlink", str(path.readlink()), str(path)]
        elif path.is_dir():
            argv += ["--ro-bind", str(path), str(path)]
    if Path("/usr/lib/python3/dist-packages").is_dir():
        argv += ["--tmpfs", "/usr/lib/python3/dist-packages"]
    return argv


@dataclass(frozen=True)
class Interpreter:
    """The Python that runs the project, and the packages the project needs."""

    program: str
    prefix: str
    packages: str
    roots: Sequence[str] = ("src", "")  # where the tree's modules are imported from
    generated: str = ""  # files that only the project's build makes, laid out like the tree
    gaps: Sequence[str] = ()  # why some of the project's code cannot be run or compared

    @classmethod
    def inspect(cls, python: str) -> Interpreter:
        code = (
            "import json,os,sys,sysconfig;"
            "print(json.dumps([os.path.realpath(sys.executable),"
            "os.path.realpath(sys.base_prefix),sysconfig.get_paths()['purelib']]))"
        )
        try:
            done = subprocess.run(
                [python, "-I", "-c", code], capture_output=True, text=True, timeout=30, check=True
            )
            return cls(*json.loads(done.stdout))
        except (OSError, subprocess.SubprocessError, ValueError, TypeError) as exc:
            raise SandboxUnavailable(f"cannot inspect the interpreter {python}") from exc


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True).stdout


def export_tree(repo: Path, sha: str, target: Path, python: Interpreter | None = None) -> None:
    """The committed files of ``sha``. Modules written at build time are missing from a commit;
    the prepared build, or the installed package, supplies them when there is one."""
    target.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(_git(repo, "archive", sha))) as archive:
        archive.extractall(target, filter="data")
    if python is None:
        return
    if python.generated:
        made = Path(python.generated)
        for path in made.rglob("*"):
            inside = target / path.relative_to(made)
            if path.is_file() and not inside.exists():
                inside.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, inside)
        return
    packages = python.packages
    for root in (target / "src", target):
        for package in sorted(root.iterdir()) if root.is_dir() else ():
            installed = Path(packages) / package.name
            if not (package / "__init__.py").is_file() or not installed.is_dir():
                continue
            for name in ("version.py", "_version.py"):
                if (installed / name).is_file() and not (package / name).exists():
                    shutil.copyfile(installed / name, package / name)


@dataclass
class Sandbox:
    trees: Path  # holds base/ and head/
    interpreter: Interpreter
    timeout_s: int = RUN_TIMEOUT_S
    _program: str = field(default_factory=require_sandbox)

    def _argv(self, side: str) -> list[str]:
        python = self.interpreter
        argv = [
            "prlimit", f"--as={MEMORY_KIB * 1024}", "--core=0", "nice", "-n", "10",
            self._program, "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
            *system_mounts(), "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
        ]
        # public, and some packages read them while they are imported or ask for the user's name
        for name in ("/etc/ssl/certs", "/etc/passwd"):
            argv += ["--ro-bind-try", name, name]
        for path in dict.fromkeys((python.prefix, python.packages)):
            if not Path(path).is_relative_to("/usr"):
                argv += ["--ro-bind", path, path]
        argv += ["--ro-bind", str(self.trees / side), "/orig", "--tmpfs", "/tree"]
        for key, value in {
            "PATH": "/usr/bin:/bin", "HOME": "/tmp", "LANG": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": ":".join(
                [*(f"/tree/{root}".rstrip("/") for root in python.roots), python.packages]
            ),
        }.items():
            argv += ["--setenv", key, value]
        return argv

    def _run(self, argv: list[str], script: str | None = None) -> RunResult:
        try:
            done = subprocess.run(
                argv, input=script, capture_output=True, text=True, errors="replace",
                timeout=self.timeout_s,
            )
        except subprocess.TimeoutExpired:
            return RunResult(124, f"timed out after {self.timeout_s} s", timed_out=True)
        output = (done.stdout + done.stderr).strip()
        if len(output) > MAX_OUTPUT_CHARS:
            output = output[:4000] + "\n[...]\n" + output[-(MAX_OUTPUT_CHARS - 4000):]
        return RunResult(done.returncode, output)

    def script(self, side: str, source: str) -> RunResult:
        """Run one standalone script from an empty directory; the tree is only on the path."""
        self._check(side)
        if len(source.encode("utf-8")) > MAX_SCRIPT_BYTES:
            return RunResult(64, "the script is too large")
        command = (
            'cat > /tmp/repro.py && cp -a /orig/. /tree && mkdir /tmp/cwd && cd /tmp/cwd '
            '&& exec "$0" -B /tmp/repro.py < /dev/null'
        )
        return self._run(
            [*self._argv(side), "/bin/sh", "-c", command, self.interpreter.program], source
        )

    def pytest(self, side: str, args: list[str]) -> RunResult:
        self._check(side)
        command = 'cp -a /orig/. /tree && cd /tree && exec "$0" -B -m pytest "$@" < /dev/null'
        return self._run([
            *self._argv(side), "/bin/sh", "-c", command, self.interpreter.program,
            "-q", "-o", "addopts=", "-p", "no:cacheprovider", *args,
        ])

    @staticmethod
    def _check(side: str) -> None:
        if side not in SIDES:
            raise ValueError(f"side must be one of {SIDES}")


def _take(path: Path) -> bytes:
    """Remove a request and return it. Links and special files read as an empty request."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        raw = b""
    else:
        with open(descriptor, "rb") as handle:
            regular = stat.S_ISREG(os.fstat(descriptor).st_mode)
            raw = handle.read(2 * MAX_SCRIPT_BYTES) if regular else b""
    path.unlink()
    return raw


@contextmanager
def broker(workspace: Path, sandbox: Sandbox, workers: int = 2) -> Iterator[Path]:
    """Answer the run requests that arrive in the yielded directory while the block is active.
    The directory lies outside the workspace; the agent gets it as a mount at ``QUEUE_DIR``."""
    queue = Path(tempfile.mkdtemp(prefix="queue-", dir=sandbox.trees))
    (workspace / QUEUE_DIR).mkdir()
    (workspace / CLIENT_NAME).write_text(CLIENT, encoding="utf-8")
    stop = threading.Event()

    def answer(name: str, raw: bytes) -> None:
        try:
            request = json.loads(raw)
            args = request.get("pytest")
            if args is not None:
                result = sandbox.pytest(request["side"], [str(arg) for arg in args])
            else:
                result = sandbox.script(request["side"], str(request["script"]))
        except Exception as exc:  # noqa: BLE001 - a bad request must get an answer, not a hang
            result = RunResult(64, f"bad request: {type(exc).__name__}: {exc}")
        # the directory belongs to the agent: write a fresh file, never through a planted link
        with tempfile.NamedTemporaryFile("w", dir=queue, delete=False, encoding="utf-8") as part:
            json.dump({"exit": result.exit_code, "output": result.output}, part)
        Path(part.name).replace(queue / f"{name}.answer")

    def serve() -> None:
        with ThreadPoolExecutor(workers) as pool:
            while not stop.is_set():
                for path in sorted(queue.glob("*.request")):
                    pool.submit(answer, path.stem, _take(path))
                time.sleep(0.05)

    thread = threading.Thread(target=serve, name="sandbox-broker", daemon=True)
    thread.start()
    try:
        yield queue
    finally:
        stop.set()
        thread.join()
        shutil.rmtree(queue, ignore_errors=True)


def local_interpreter(repo: Path) -> str | None:
    """The interpreter of the project's own virtual environment, if it has one."""
    local = repo / ".venv" / "bin" / "python"
    return str(local) if local.exists() else None
