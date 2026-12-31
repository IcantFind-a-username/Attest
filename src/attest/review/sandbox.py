"""Run scripts and commands against one of two exported trees, without network or secrets.

The model never executes project code itself. It drops a request in its workspace; the broker in
this process copies the script out of the request and runs it in a fresh namespace that holds the
system libraries, the project's toolchains and packages, and a throw-away view of the tree: what a
run writes goes to memory and ends with it.
"""

from __future__ import annotations

import filecmp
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
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath

from attest.review.toolchains import Step, Toolchains

SIDES = ("base", "head")
RUN_TIMEOUT_S = 180
STEP_TIMEOUT_S = 1800  # a step that is cut off costs the whole review
HOME = "/home/dev"  # of the project's code; holds what its package managers fetched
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
"""usage: python3 run.py base|head SCRIPT          a script of yours, by its ending
       python3 run.py base|head pytest ARGS...  the project's pytest
       python3 run.py base|head -- COMMAND...   any command, from the root of the tree"""
import json, os, pathlib, sys, time, uuid
if len(sys.argv) < 3 or sys.argv[1] not in ("base", "head"):
    sys.exit(__doc__)
request = {"side": sys.argv[1]}
if sys.argv[2] == "pytest":
    request["pytest"] = sys.argv[3:]
elif sys.argv[2] == "--":
    request["command"] = sys.argv[3:]
else:
    script = pathlib.Path(sys.argv[2])
    request["ending"], request["script"] = script.suffix, script.read_text(encoding="utf-8")
queue = pathlib.Path(__file__).resolve().parent / ".queue"
name = uuid.uuid4().hex
part = queue / (name + ".part")
deadline = time.monotonic() + 100  # the shell of an agent ends a command soon after that
while not (queue / "ready").exists():
    if time.monotonic() > deadline:
        print("not run: the programs are still being prepared; read on and repeat this later")
        sys.exit(75)
    time.sleep(0.1)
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
    before: str | None = None  # the same for base, if the build makes something else of its tree
    gaps: Sequence[str] = ()  # why some of the project's code cannot be run or compared

    def of(self, side: str) -> Interpreter:
        if side == "head" or self.before is None:
            return self
        return replace(self, generated=self.before)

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


def _archive(repo: Path, sha: str) -> bytes:
    """Every file of ``sha`` as a tar. Projects mark what their releases leave out, often the tests
    and the docs. Only a git folder's own attributes overrule that, and the one of ``repo`` is not
    ours to change; so this is a second folder over the same objects."""
    ours = _git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    with tempfile.TemporaryDirectory(prefix="attest-git-") as scratch:
        folder = Path(scratch)
        for entry in Path(ours.decode().rstrip("\n")).iterdir():
            if entry.name not in ("HEAD", "info"):
                (folder / entry.name).symlink_to(entry)
        (folder / "HEAD").write_text(f"{sha}\n", encoding="ascii")
        (folder / "info").mkdir()
        (folder / "info" / "attributes").write_text("* -export-ignore\n", encoding="ascii")
        return _git(repo, f"--git-dir={folder}", "archive", sha)


def _inside(member: tarfile.TarInfo, target: str) -> tarfile.TarInfo | None:
    """A link that leads out of the tree would show nothing in the sandbox: it is left out."""
    try:
        return tarfile.data_filter(member, target)
    except tarfile.FilterError:
        return None


def export_tree(repo: Path, sha: str, target: Path) -> None:
    """The committed files of ``sha``."""
    target.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(_archive(repo, sha))) as archive:
        archive.extractall(target, filter=_inside)


def add_generated(target: Path, python: Interpreter) -> None:
    """Modules written at build time are missing from a commit; the prepared build, or the installed
    package, supplies them."""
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


def make_repository(repo: Path, sha: str, target: Path) -> None:
    """Make the exported tree of ``sha`` a repository of one commit with the project's nearest tag:
    many builds list their files and derive their version with git. A real clone would fail wherever
    ``repo`` itself is a partial one."""
    identity = ("-c", "user.name=attest", "-c", "user.email=attest@localhost")
    plain = ("core.hooksPath=/dev/null", "commit.gpgSign=false", "tag.gpgSign=false")
    quiet = [part for setting in plain for part in ("-c", setting)]
    _git(target, "init", "-q", "--template=")
    # the files as they are: the tree's own attributes may ask for conversions
    (target / ".git" / "info").mkdir()
    (target / ".git" / "info" / "attributes").write_text(
        "* -text !eol !filter !working-tree-encoding\n", encoding="utf-8"
    )
    _git(target, *quiet, "add", "-A", "-f")
    for line in os.fsdecode(_git(repo, "ls-tree", "-r", "-z", sha)).split("\0"):
        if line.startswith("160000 commit "):  # a submodule: the commit of it that belongs here
            commit, name = line.removeprefix("160000 commit ").split("\t", 1)
            _git(target, "update-index", "--add", "--cacheinfo", f"160000,{commit},{name}")
    _git(target, *identity, *quiet, "commit", "-q", "--no-verify", "-m", "reviewed tree")
    try:
        tag = _git(repo, "describe", "--tags", "--abbrev=0", sha).decode().strip()
    except subprocess.CalledProcessError:
        return
    _git(target, *quiet, "tag", tag)
    # on a branch, some ask the branch for the version instead of the tag
    _git(target, *quiet, "checkout", "-q", "--detach")


def export_repository(
    repo: Path, sha: str, target: Path, python: Interpreter | None = None
) -> None:
    export_tree(repo, sha, target)
    if python:
        add_generated(target, python)
    make_repository(repo, sha, target)


def remove(place: Path) -> None:
    """Delete a folder that project code wrote to. Some package managers take away the right to
    write to what they fetched, and the system the right to read what a layer needs for itself."""
    if place.exists():
        subprocess.run(["chmod", "-R", "u+rwX", str(place)], capture_output=True)
        shutil.rmtree(place, ignore_errors=True)


def _layer(target: str, lower: str, upper: str) -> str:
    """Shell that lets ``target`` show ``lower``, with everything that is written in ``upper``."""
    return (
        f"mkdir -p {upper}/up {upper}/work; mount -t overlay overlay {target} -o userxattr,"
        f"lowerdir={lower},upperdir={upper}/up,workdir={upper}/work; "
    )


@dataclass
class Sandbox:
    trees: Path  # holds base/ and head/
    interpreter: Interpreter | None  # of the change's Python project, if it has one
    tools: Toolchains = field(default_factory=Toolchains)
    timeout_s: int = RUN_TIMEOUT_S
    # What package managers fetched and compiled for base. Head sees it, and what its own steps
    # write lies in a layer over it: base stays free of head, and so does the next review.
    home: Path | None = None
    earlier: Path | None = None  # base's tree of an earlier review, as its builds left it
    _program: str = field(default_factory=require_sandbox)

    def __post_init__(self) -> None:
        self.home = self.home or self.trees / "home"
        for place in (self.home, self.trees / "home-of-head" / "up"):
            place.mkdir(parents=True, exist_ok=True)
        # Not the host's files, which name other machines and people. Tests start servers of their
        # own; Java looks up the home folder by user, and some packages the name while imported.
        (self.trees / "etc").mkdir(exist_ok=True)
        for name, text in (
            ("hosts", "127.0.0.1 localhost\n::1 localhost\n"),
            ("passwd", f"dev:x:{os.getuid()}:{os.getgid()}::{HOME}:/bin/sh\n"
                       "nobody:x:65534:65534::/nonexistent:/bin/false\n"),
        ):
            (self.trees / "etc" / name).write_text(text, encoding="ascii")

    def _argv(self, side: str, command: list[str], step: Step | None = None) -> list[str]:
        """``step`` is a preparation: it writes to the tree itself, and may have the network."""
        self._check(side)
        python = self.interpreter
        argv = [
            # not the address space: some runtimes reserve much more than they ever use
            "prlimit", f"--data={MEMORY_KIB * 1024}", "--core=0", "nice", "-n", "10",
            self._program, "--unshare-user", "--uid", "0", "--gid", "0", "--cap-add", "ALL",
            "--die-with-parent", "--clearenv", *system_mounts(),
            "--dev-bind", "/proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/mnt",
        ]
        # some packages read the first while they are imported; without the links there is no awk
        for name in ("/etc/ssl/certs", "/etc/alternatives"):
            argv += ["--ro-bind-try", name, name]
        for name in NETWORK_FILES if step and step.network else ():
            if Path(name).exists():
                argv += ["--ro-bind", str(Path(name).resolve()), name]
        for name in ("passwd", *(() if step and step.network else ("hosts",))):
            argv += ["--ro-bind", str(self.trees / "etc" / name), f"/etc/{name}"]
        packages = (python.prefix, python.packages) if python else ()
        for path in dict.fromkeys((*packages, *self.tools.folders)):
            if not Path(path).is_relative_to("/usr"):
                argv += ["--ro-bind", path, path]
        tree, home, own = self.trees / side, self.home, self.trees / "home-of-head"
        layers = ""
        if step:
            argv += ["--bind", str(tree), "/tree"]
        else:
            argv += ["--ro-bind", str(tree), "/mnt/low/tree", "--dir", "/tree"]
            layers = _layer("/tree", "/mnt/low/tree", "/mnt/tree")
        if step and side != "head":
            argv += ["--bind", str(home), HOME]
        else:
            argv += ["--ro-bind", str(home), "/mnt/low/home", "--dir", HOME]
            below = "/mnt/low/home"
            if step:
                argv += ["--bind", str(own), "/mnt/home"]
            elif side == "head":
                argv += ["--ro-bind", str(own / "up"), "/mnt/low/own"]
                below = "/mnt/low/own:/mnt/low/home"
            layers += _layer(HOME, below, "/mnt/home")
        roots = [f"/tree/{root}".rstrip("/") for root in (python.roots if python else ())]
        variables = {
            "PATH": ":".join([
                f"{HOME}/tools/bin", f"{HOME}/tools/node_modules/.bin", *self.tools.path,
                "/usr/bin", "/bin",
            ]),
            "HOME": HOME, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
            **({"PYTHONPATH": ":".join([*roots, python.packages])} if python else {}),
        }
        if python and not Path(python.prefix).is_relative_to("/usr"):
            # an extension in Rust or C++ is linked against the library of this very Python
            variables |= dict.fromkeys(("LIBRARY_PATH", "LD_LIBRARY_PATH"), f"{python.prefix}/lib")
        return [
            # The outer namespace holds nothing but these mounts. It has full rights over them, lays
            # the layers, and hands over to a second one without any rights.
            *argv, "/bin/sh", "-c", f'set -e; {layers}exec "$@"', "sh",
            self._program, "--dev-bind", "/", "/", "--tmpfs", "/mnt",
            "--unshare-all", *(["--share-net"] if step and step.network else []),
            "--hostname", "localhost",  # a name that can be looked up
            "--uid", str(os.getuid()), "--gid", str(os.getgid()), "--cap-drop", "ALL",
            "--proc", "/proc", "--die-with-parent", "--new-session", "--clearenv",
            *(part for name, value in variables.items() for part in ("--setenv", name, value)),
            *command,
        ]

    def _run(
        self, argv: list[str], script: str | None = None, timeout_s: float | None = None
    ) -> RunResult:
        limit = timeout_s or self.timeout_s
        try:
            done = subprocess.run(
                argv, input=script, capture_output=True, text=True, errors="replace", timeout=limit
            )
        except subprocess.TimeoutExpired:
            return RunResult(124, f"timed out after {limit} s", timed_out=True)
        output = (done.stdout + done.stderr).strip()
        if len(output) > MAX_OUTPUT_CHARS:
            output = output[:4000] + "\n[...]\n" + output[-(MAX_OUTPUT_CHARS - 4000):]
        return RunResult(done.returncode, output)

    @property
    def endings(self) -> list[str]:
        return [*([".py"] if self.interpreter else []), *self.tools.runs]

    def script(
        self, side: str, source: str, ending: str = ".py", timeout_s: float | None = None
    ) -> RunResult:
        """Run one standalone script. A Python one starts in an empty directory with the tree on
        its path; any other one lies at the root of the tree, where its imports are looked up."""
        if len(source.encode("utf-8")) > MAX_SCRIPT_BYTES:
            return RunResult(64, "the script is too large")
        if ending not in self.endings:
            return RunResult(64, f"no program for {ending!r}; known: {' '.join(self.endings)}")
        if self.interpreter and ending == ".py":
            command = (
                'cat > /tmp/repro.py && mkdir /tmp/cwd && cd /tmp/cwd '
                '&& exec "$0" -B /tmp/repro.py < /dev/null'
            )
            program = self.interpreter.program
        else:
            command = f'cd /tree && cat > repro{ending} && exec "$0" repro{ending} < /dev/null'
            program = self.tools.runs[ending]
        return self._run(self._argv(side, ["/bin/sh", "-c", command, program]), source, timeout_s)

    def command(self, side: str, args: list[str]) -> RunResult:
        """Run any command from the root of the tree."""
        command = 'cd /tree && exec "$@" < /dev/null'
        return self._run(self._argv(side, ["/bin/sh", "-c", command, "sh", *args]))

    def pytest(self, side: str, args: list[str]) -> RunResult:
        if self.interpreter is None:
            return RunResult(64, "this change has no Python project")
        return self.command(side, [
            self.interpreter.program, "-B", "-m", "pytest",
            "-q", "-o", "addopts=", "-p", "no:cacheprovider", *args,
        ])

    def prepare(self, side: str, step: Step) -> RunResult:
        """Carry out one step in the tree itself; every later run starts from what it left."""
        if not (self.trees / side / step.where).is_dir():
            return RunResult(0, "")  # the other side has a project here, this one does not
        command = 'cd "$0" && exec sh -ec "$1" < /dev/null'
        return self._run(self._argv(
            side, ["/bin/sh", "-c", command, str(PurePosixPath("/tree", step.where)), step.command],
            step,
        ), timeout_s=STEP_TIMEOUT_S)

    def prepare_both(
        self, progress: Callable[[str], None] = lambda _: None
    ) -> dict[Step, dict[str, RunResult]]:
        """Carry out every step, on base first, and return those that failed. After a step that was
        cut off, the rest of its project would only fail as well, and is left out."""
        failed: dict[Step, dict[str, RunResult]] = {}
        for side in SIDES:
            if kept := {str(PurePosixPath(s.where, s.keep)) for s in self.tools.steps if s.keep}:
                old = self.trees / "base" if side == "head" else self.earlier
                if old and old.is_dir():
                    self._go_on_from(old, self.trees / side, kept)
            for step in self.tools.of(side):
                if any(
                    cut.project == step.project and done.timed_out
                    for cut, sides in failed.items() for at, done in sides.items()
                    if at == side or cut.base_only
                ):
                    continue
                progress(f"{side}: {step.label}")
                done = self.prepare(side, step)
                if done.exit_code:
                    failed.setdefault(step, {})[side] = done
        return failed

    @staticmethod
    def _go_on_from(old: Path, new: Path, kept: set[str]) -> None:
        """Give a tree what builds left in another one. The build tools compile a file again when it
        is newer than their output, so the time of a file must tell whether it is the same."""
        for folder, inner, names in os.walk(new):
            inner[:] = [name for name in inner if name != ".git"]
            for path in (Path(folder, name) for name in names):
                before = old / path.relative_to(new)
                if path.is_symlink():
                    continue
                if before.is_file() and filecmp.cmp(path, before, shallow=False):
                    shutil.copystat(before, path)
                else:
                    os.utime(path)
        for name in kept:
            if (old / name).is_dir() and not (new / name).exists():
                (new / name).parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(["cp", "-a", str(old / name), str(new / name)], check=True)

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
def broker(
    workspace: Path, sandbox: Sandbox, ready: threading.Event, workers: int = 2
) -> Iterator[Path]:
    """Answer the run requests that arrive in the yielded directory while the block is active, from
    the moment when the sandbox is ``ready``.
    The directory lies outside the workspace; the agent gets it as a mount at ``QUEUE_DIR``."""
    queue = Path(tempfile.mkdtemp(prefix="queue-", dir=sandbox.trees))
    (workspace / QUEUE_DIR).mkdir()
    (workspace / CLIENT_NAME).write_text(CLIENT, encoding="utf-8")
    stop = threading.Event()

    def answer(name: str, raw: bytes) -> None:
        try:
            request = json.loads(raw)
            side = request["side"]
            if "pytest" in request:
                result = sandbox.pytest(side, [str(arg) for arg in request["pytest"]])
            elif "command" in request:
                result = sandbox.command(side, [str(arg) for arg in request["command"]])
            else:
                result = sandbox.script(side, str(request["script"]), str(request["ending"]))
        except Exception as exc:  # noqa: BLE001 - a bad request must get an answer, not a hang
            result = RunResult(64, f"bad request: {type(exc).__name__}: {exc}")
        # the directory belongs to the agent: write a fresh file, never through a planted link
        with tempfile.NamedTemporaryFile("w", dir=queue, delete=False, encoding="utf-8") as part:
            json.dump({"exit": result.exit_code, "output": result.output}, part)
        Path(part.name).replace(queue / f"{name}.answer")

    def serve() -> None:
        while not ready.wait(0.05):
            if stop.is_set():
                return
        (queue / "ready").unlink(missing_ok=True)
        (queue / "ready").touch()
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
