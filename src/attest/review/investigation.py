"""Agent-led review of one committed change: find, replay, sort, report.

A strong finder searches the change with full access to both trees. What it says is not believed:
this process replays each script three times per side, looks up the sentence that a finding rests on
in the tree, and puts together what has one cause. No model takes part in any of that.

A finding that replays is a bug when the project says in writing what is right, or when what
happens is a plain breakdown. When behavior only changed and nothing says whether that was wanted,
it is a question to the maintainer, whose answer is kept. Nothing is cut to a number.

A review that is stopped leaves its finished sessions and replays behind. The same command goes on
from there: what has ended is never done again, whatever it said.

The result carries no receipt, and nothing in this module posts to a pull request.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import resource
import shlex
import shutil
import subprocess
import threading
import time
import tomllib
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import ExitStack
from dataclasses import asdict, dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from attest.review.agents import Agent, AgentRun
from attest.review.kept import Kept, kept
from attest.review.ledger import Ledger
from attest.review.parts import split
from attest.review.run import make_task_id
from attest.review.sandbox import (
    MAX_SCRIPT_BYTES,
    SIDES,
    Interpreter,
    RunResult,
    Sandbox,
    add_generated,
    broker,
    export_tree,
    local_interpreter,
    make_repository,
    remove,
)
from attest.review.toolchains import Toolchains

SCHEMA = "attest.investigation.v4"
REPLAYS = 3
REPLAY_TIMEOUT_S = 600  # a script that compiles takes longer here than it took its finder
MAX_FINDINGS_PER_FINDER = 40
SESSIONS = 4  # at the same time
HEAD_START_S = 5  # of the preparation; a longer one goes on while the finders read
# What a finding rests on: a sentence of the project, a breakdown that nobody can want, or nothing
# but the fact that something behaves differently now.
BASES = ("written", "broken", "changed")
MIN_QUOTE = 10  # characters
ANSWERS = Path(".attest", "intended.json")


class InvestigationError(RuntimeError):
    """The change could not be reviewed. This is never the same as finding nothing."""


@dataclass
class Finding:
    id: str
    finder: str
    title: str
    claim: str
    file: str
    line: int
    trigger: str
    severity: str
    script: str  # the source text
    ending: str = ".py"  # of the script's file; it names the program
    text: str = ""  # of the line that the finding names
    cause: str = ""
    basis: str = "changed"
    source: str = ""  # with the basis "written": the file, and the sentence that is in it
    quote: str = ""
    question: str = ""  # to the maintainer, with the basis "changed"
    kind: str = "regression"  # or "new": wrong behavior that base did not have yet
    replay: dict[str, list[int]] = field(default_factory=dict)
    failure: str = ""
    base_failure: str = ""  # only for the kind "new"
    valid: bool = False


@dataclass
class Investigation:
    task_id: str
    base_sha: str
    head_sha: str
    findings: list[Finding] = field(default_factory=list)
    # finding ids by cause, the one that speaks for the others first
    bugs: list[list[str]] = field(default_factory=list)
    questions: list[list[str]] = field(default_factory=list)
    minor: list[str] = field(default_factory=list)
    answered: list[str] = field(default_factory=list)  # questions that the maintainer settled
    roles: list[dict[str, Any]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    elapsed_s: float = 0.0
    cpu_s: float = 0.0  # processor time of the programs, scripts and agents
    parts: list[list[str]] = field(default_factory=list)  # of a change that was shared out
    # by a script's ending what reproduces a finding, with the script's file in the place of {}
    commands: dict[str, str] = field(default_factory=dict)
    resumed: bool = False  # a stopped review that went on; both times count from there

    @property
    def complete(self) -> bool:
        return not self.problems

    def finding(self, finding_id: str) -> Finding:
        return next(f for f in self.findings if f.id == finding_id)


def _cpu_s() -> float:
    """The processor time of every program that ended so far."""
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    return used.ru_utime + used.ru_stime


def _git_text(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True)
    return done.stdout.decode("utf-8", errors="replace")


def files(repo: Path, base_sha: str, head_sha: str) -> tuple[list[str], list[str]]:
    """The files of the two trees, and those that differ."""
    trees = [_git_text(repo, "ls-tree", "-rz", "--name-only", sha) for sha in (base_sha, head_sha)]
    changed = _git_text(repo, "diff", "-z", "--name-only", "--no-renames", base_sha, head_sha)
    return sorted({*"".join(trees).split("\0")} - {""}), changed.split("\0")[:-1]


def _prompt(name: str) -> str:
    return resources.files("attest.data").joinpath(name).read_text(encoding="utf-8")


def _store(path: Path, values: Any) -> None:
    """Write a file that is there as a whole or not at all."""
    part = path.with_name(f"{path.name}.part")
    part.write_text(json.dumps(values, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(part, path)


def _load_list(path: Path) -> list[dict[str, Any]]:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{path.name} is missing")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise ValueError(f"{path.name} is not a list of objects")
    return data


def read_findings(workspace: Path, finder: str, change: Path) -> tuple[list[Finding], list[str]]:
    """The usable findings a finder handed in, and what was dropped and why."""
    findings: list[Finding] = []
    dropped: list[str] = []
    items = list(enumerate(_load_list(workspace / "findings.json"), 1))
    ranked = sorted(items, key=lambda numbered: numbered[1].get("severity") != "major")
    taken = {number for number, _ in ranked[:MAX_FINDINGS_PER_FINDER]}  # minor ones go first
    for number, item in items:
        try:
            if number not in taken:
                raise ValueError("over the limit of findings")
            script = workspace / Path(str(item["script"])).name
            if script.is_symlink() or not script.is_file():
                raise ValueError("the script is missing")
            if script.stat().st_size > MAX_SCRIPT_BYTES:
                raise ValueError("the script is too large")
            texts: dict[str, Any] = {
                key: str(item[key]).strip() for key in ("title", "claim", "file", "trigger")
            }
            if not all(texts[key] for key in ("title", "claim", "file")):
                raise ValueError("an empty field")
            if item["basis"] not in BASES:
                raise ValueError("no basis")
            texts |= {key: _one_line(str(item.get(key) or "")) for key in ("cause", "question")}
            line = int(item["line"])
            finding = Finding(
                id=f"{finder}-{number}", finder=finder, line=line,
                severity="major" if item["severity"] == "major" else "minor",
                script=script.read_text(encoding="utf-8"), ending=script.suffix,
                basis=item["basis"], text=_line(change, texts["file"], line), **texts,
            )
            if finding.basis == "written":
                source, quote = str(item.get("source")), str(item.get("quote") or "")
                if _quoted(change, source, quote):
                    finding.source = source.removeprefix("/change/")
                    finding.quote = _one_line(quote)
                else:
                    finding.basis = "changed"
            findings.append(finding)
        except (KeyError, TypeError, ValueError) as exc:
            dropped.append(f"{finder}: finding {number} dropped: {type(exc).__name__}: {exc}")
    return findings, dropped


def replay(sandbox: Sandbox, finding: Finding) -> bool:
    """Valid means: head fails every time, and base always does otherwise.
    When base passes, the finding is a regression. When base fails in another way, for example
    because it lacks the feature, the finding is about behavior that the change adds.
    Returns False when a run was cut off: then nothing is known about the finding."""
    runs: dict[str, list[RunResult]] = {"base": [], "head": []}
    for side, done in runs.items():
        while len(done) < REPLAYS and not (done and done[-1].timed_out):
            done.append(
                sandbox.script(side, finding.script, finding.ending, timeout_s=REPLAY_TIMEOUT_S)
            )
        finding.replay[side] = [run.exit_code for run in done]
        finding.failure = done[-1].output[-1500:]
        if done[-1].timed_out:
            return False
    if not all(run.exit_code for run in runs["head"]):
        return True
    if all(run.exit_code == 0 for run in runs["base"]):
        finding.valid = True
    elif all(run.exit_code for run in runs["base"]):
        finding.kind = "new"
        finding.base_failure = runs["base"][0].output[-1500:]
        ends = [{_last_line(run.output) for run in runs[side]} for side in ("base", "head")]
        finding.valid = not ends[0] & ends[1]  # the same end is an old defect or a broken script
    return True


def _last_line(text: str) -> str:
    return (text.strip().splitlines() or [""])[-1]


def _inside(change: Path, file: str) -> str:
    """The text of a file of the change, or nothing."""
    path = (change / file.removeprefix("/change/")).resolve()
    if not path.is_relative_to(change.resolve()) or not path.is_file():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def _line(change: Path, file: str, number: int) -> str:
    return dict(enumerate(_inside(change, f"head/{file}").splitlines(), 1)).get(number, "").strip()


def _quoted(change: Path, file: str, quote: str) -> bool:
    """Whether the quote, more than a word, is in that file. Line breaks may differ."""
    text = _one_line(quote)
    return len(text) >= MIN_QUOTE and text in _one_line(_inside(change, file))


def _one_line(text: str) -> str:
    return " ".join(text.split())


def by_cause(findings: Sequence[Finding]) -> list[list[Finding]]:
    """The findings of one cause together: a finder names the cause of its own ones, and a line that
    two finders name is one cause. All of them are kept, so a wrong name hides nothing."""
    shared: dict[tuple[str, ...], list[Finding]] = {}
    for f in findings:
        cause = " ".join(f.cause.casefold().split())
        shared.setdefault((f.finder, cause or f.id), []).append(f)
        shared.setdefault(("", f.file, str(f.line)), []).append(f)
    group = {f.id: [f] for f in findings}
    for (finder, *_), members in shared.items():
        if not finder and len({f.finder for f in members}) == 1:
            continue
        for f in members[1:]:
            one, other = group[members[0].id], group[f.id]
            if one is not other:
                one += other
                group.update({member.id: one for member in other})
    groups = list({id(members): members for members in group.values()}.values())
    for members in groups:  # a bug speaks for the others, before all one in what worked
        members.sort(key=lambda f: (f.basis == "changed", f.kind == "new"))
    return sorted(groups, key=lambda members: -len(members))


def _answers(repo: Path) -> list[dict[str, Any]]:
    path = repo / ANSWERS
    return _load_list(path) if path.exists() else []


def intended(repo: Path, number: int) -> str:
    """Keep the maintainer's word that question ``number`` of the last review asks about something
    intended. It is not asked again as long as the line that it is about reads the same."""
    done = sorted((repo / ".attest" / "investigations").glob("*/investigation.json"))
    last = json.loads(done[-1].read_text(encoding="utf-8")) if done else {}
    groups = last.get("questions", []) if last.get("schema") == SCHEMA else []
    if not 1 <= number <= len(groups):
        raise InvestigationError(f"the last review asked no question {number}")
    asked = {f["id"]: f for f in last["findings"]}
    kept = _answers(repo)
    kept += [
        {"file": f["file"], "text": f["text"], "question": _question(Finding(**f))}
        for f in (asked[name] for name in groups[number - 1])
    ]
    _store(repo / ANSWERS, kept)
    return str(kept[-len(groups[number - 1])]["question"])


def _question(finding: Finding) -> str:
    return finding.question or f"{finding.title}: is that intended?"


class _Runner:
    """The shared state of one investigation: trees, records and the roles' workspaces."""

    def __init__(
        self, result: Investigation, record: Path, change: Path, sandbox: Sandbox,
        timeout_s: float, progress: Callable[[str], None], kept: Kept | None = None,
    ) -> None:
        self.result, self.record, self.change, self.kept = result, record, change, kept
        self.sandbox, self.timeout_s, self.progress = sandbox, timeout_s, progress
        self.preparing: Future[None] = Future()
        self.ready = threading.Event()
        self.ready_at = 0.0
        self.machine = ""  # what the task says about it

    def start(
        self, background: ThreadPoolExecutor, repo: Path, commits: Mapping[str, str],
        python: Interpreter | Callable[[], Interpreter] | None,
    ) -> None:
        """Prepare the trees in the background. The files of the commits are there already, and
        reading them takes a finder longer than most projects need."""
        self.machine = self._machine(python is not None, [
            "- `/change/prepared.txt` appears when the programs and dependencies are ready, and "
            "names what is missing. They are being prepared while you read. A run waits for them; "
            "one that ends with exit code 75 did not take place: read on and repeat it later",
        ], "planned for")
        self.preparing = background.submit(self.prepare, repo, commits, python)
        wait([self.preparing], timeout=HEAD_START_S)

    def _extra(self, started: float) -> float:
        """The seconds of a session in which nothing could be run do not count."""
        if self.preparing.done() and self.preparing.exception():
            return float("-inf")
        until = self.ready_at if self.ready.is_set() else time.monotonic()
        return max(0.0, until - started)

    def role(
        self, name: str, agent: Agent, task: str, files: dict[str, str]
    ) -> tuple[Path, AgentRun]:
        workspace, ended = self.record / name, self.record / f"{name}.json"
        if ended.is_file():
            run = AgentRun(**json.loads(ended.read_text(encoding="utf-8")))
        else:
            shutil.rmtree(workspace, ignore_errors=True)  # of a session that was stopped
            workspace.mkdir()
            for file, text in {"TASK.md": task, **files}.items():
                (workspace / file).write_text(text, encoding="utf-8")
            started = time.monotonic()
            with broker(workspace, self.sandbox, self.ready) as queue:
                run = agent.run(
                    workspace,
                    "Read TASK.md in the current directory and carry it out completely. "
                    f"You are stopped after {self.timeout_s / 60:.0f} minutes.",
                    {"/change": self.change}, queue, self.record / f"{name}.log", self.timeout_s,
                    self.progress, lambda: self._extra(started),
                )
            if self.preparing.done():
                self.preparing.result()  # or raise why nothing can be run
            _store(ended, asdict(run))
        self.result.roles.append({
            "role": name, "agent": agent.label, "exit": run.exit_code, "tokens": run.tokens,
            "elapsed_s": round(run.elapsed_s, 1), "error": run.error,
        })
        return workspace, run

    def replay(self, finding: Finding) -> bool:
        ended = self.record / "replays" / f"{finding.id}.json"
        kept = ("kind", "replay", "failure", "base_failure", "valid")
        if ended.is_file():
            values = json.loads(ended.read_text(encoding="utf-8"))
            for key in kept:
                setattr(finding, key, values[key])
            return bool(values["whole"])
        whole = replay(self.sandbox, finding)
        _store(ended, {**{key: getattr(finding, key) for key in kept}, "whole": whole})
        return whole

    @staticmethod
    def trouble(name: str, run: AgentRun) -> list[str]:
        if run.timed_out:
            return [f"{name}: stopped at the time limit"]
        if run.exit_code != 0:
            reason = f": {run.error}" if run.error else ""
            return [f"{name}: ended with exit code {run.exit_code}{reason}"]
        return []

    def prepare(
        self, repo: Path, commits: Mapping[str, str],
        python: Interpreter | Callable[[], Interpreter] | None,
    ) -> None:
        """Fetch and build what the projects of both trees need."""
        python = python() if callable(python) else python
        self.sandbox.interpreter = python
        for side, sha in commits.items():
            if python:
                add_generated(self.change / side, python.of(side))
            make_repository(repo, sha, self.change / side)
        failed = self.sandbox.prepare_both(self.progress)
        if self.kept:
            self.kept.failed = [
                step.label for step, sides in failed.items()
                if "base" in sides and not sides["base"].timed_out
            ]
        missing = [*(python.gaps if python else ()), *self.sandbox.tools.gaps]
        for step, sides in failed.items():
            why = dict.fromkeys(_last_line(done.output)[:300] for done in sides.values())
            missing.append(f"{step.label} failed on {' and '.join(sides)}: {' / '.join(why)}")
        self.result.problems[:0] = missing
        self.result.commands = _commands(repo, python, self.sandbox.tools)
        self.machine = self._machine(
            python is not None, [f"- missing: {problem}" for problem in missing]
        )
        part = self.record / "prepared.txt"
        part.write_text(self.machine, encoding="utf-8")
        part.replace(self.change / "prepared.txt")
        self.ready_at = time.monotonic()
        self.ready.set()

    def _machine(self, python: bool, more: list[str], state: str = "prepared in") -> str:
        tools = self.sandbox.tools
        lines = [f"- `{ending}` runs with `{program}`" for ending, program in [
            *([(".py", "python")] if python else []), *tools.runs.items()]]
        lines += [f"- installed: {version}" for version in tools.versions]
        lines += [f"- {state} both trees: {step.label}" for step in tools.steps]
        return "\n".join(["\n## This machine", "Scripts by their ending:", *lines, *more, ""])

    def find(self, name: str, agents: Sequence[Agent], part: str = "") -> list[Finding] | None:
        """What the first agent hands in. When its service ends the session, for example because it
        takes the change for an attack, the next agent reads the change as well, and what the first
        one had handed in is kept. None means that no agent handed in a list."""
        problems: list[str] = []
        found: list[Finding] | None = None
        for number, agent in enumerate(agents, 1):
            place = name if number == 1 else f"{name}-{number}"
            workspace, run = self.role(
                place, agent, f"{_prompt('finder.md')}{self.machine}{part}", {}
            )
            trouble = self.trouble(place, run)
            try:
                findings, dropped = read_findings(workspace, place, self.change)
            except (OSError, ValueError) as exc:
                trouble.append(f"{place}: no usable result: {exc}")
            else:
                found = [*(found or []), *findings]
                self.result.problems += dropped
            if not trouble:
                return found  # one whole session is enough
            problems += trouble
            if run.timed_out:
                break
            self.progress(f"{place}: {agent.label} did not finish")
        self.result.problems += problems
        return found


def _tasks(parts: list[list[str]]) -> list[str]:
    """What each session is told about its share of the change. A last one follows what crosses
    the parts. A change that one session can read is not shared."""
    if not parts:
        return [""]
    listed = "\n".join(f"{n}. {', '.join(part)}" for n, part in enumerate(parts, 1))
    texts = tomllib.loads(_prompt("parts.toml"))
    return [
        *(texts["one"].format(count=len(parts) + 1, part="\n".join(f"- {name}" for name in part))
          for part in parts),
        texts["between"].format(count=len(parts) + 1, parts=listed),
    ]


def _open_record(repo: Path, task_id: str, plan: dict[str, Any]) -> tuple[Path, int, bool]:
    """The folder of this review with its lock, and whether the same review was stopped there."""
    home = repo / ".attest" / "investigations"
    asked = json.loads(json.dumps(plan))
    for path in sorted(home.glob("*/plan.json"), reverse=True):
        if (path.parent / "investigation.json").exists():
            continue
        lock = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # else it is still at work
            if json.loads(path.read_text(encoding="utf-8")) == asked:
                return path.parent, lock, True
        except (OSError, ValueError):
            pass
        os.close(lock)
    record = home / task_id
    (record / "replays").mkdir(parents=True)
    part = record / "plan.json.part"
    part.write_text(json.dumps(asked, indent=1), encoding="utf-8")
    lock = os.open(part, os.O_RDONLY | os.O_CLOEXEC)
    fcntl.flock(lock, fcntl.LOCK_EX)
    os.replace(part, record / "plan.json")  # nobody sees it without its lock
    return record, lock, False


def investigate(
    repo: Path,
    *,
    base_sha: str,
    head_sha: str,
    finders: Sequence[Agent],
    interpreter: Interpreter | Callable[[], Interpreter] | None,
    timeout_s: float,
    tools: Toolchains | None = None,
    progress: Callable[[str], None] = lambda _: None,
) -> Investigation:
    """Review ``base_sha..head_sha``. An ``interpreter`` that is a function prepares one, while the
    finders already read. Raises when no finder produced a result."""
    if not finders:
        raise InvestigationError("a finder is needed")
    started, cpu_before = time.monotonic(), _cpu_s()
    tools = tools or Toolchains()
    rules = [_prompt(name) for name in ("finder.md", "parts.toml")]
    rules.append(Path(__file__).read_text(encoding="utf-8"))
    answers = _answers(repo)
    task_id = make_task_id(f"{base_sha}:{head_sha}:{time.time_ns()}")
    record, lock, resumed = _open_record(repo, task_id, {
        "base_sha": base_sha, "head_sha": head_sha, "timeout_s": timeout_s,
        "finders": [a.label for a in finders], "tools": asdict(tools), "answers": answers,
        "interpreter": asdict(interpreter) if isinstance(interpreter, Interpreter)
        else interpreter and "prepared",
        "rules": hashlib.sha256("\0".join(rules).encode()).hexdigest(),
    })
    result = Investigation(record.name, base_sha, head_sha, resumed=resumed)
    if resumed:
        progress(f"going on with the stopped review {record.name}")
    change = record / "change"
    remove(change)
    ended = False
    commits = dict(zip(SIDES, (base_sha, head_sha), strict=True))
    background, held = ThreadPoolExecutor(1), ExitStack()
    last: Kept | None = None
    try:
        for side, sha in commits.items():
            export_tree(repo, sha, change / side)
        diff = _git_text(
            repo, "-c", "core.quotePath=false", "diff", "--no-color", "--no-ext-diff",
            base_sha, head_sha,
        )
        title = _git_text(repo, "log", "--reverse", "--format=%B", f"{base_sha}..{head_sha}")
        (change / "change.diff").write_text(diff, encoding="utf-8")
        (change / "title.txt").write_text(title, encoding="utf-8")
        said = "".join(f"- {a['file']}: {a['question']} Yes.\n" for a in answers)
        (change / "intended.txt").write_text(said, encoding="utf-8")
        last = held.enter_context(kept(repo, tools.versions))
        sandbox = Sandbox(
            change, None, tools,
            home=last.home if last else None, earlier=last.tree if last else None,
        )
        runner = _Runner(result, record, change, sandbox, timeout_s, progress, last)
        runner.start(background, repo, commits, interpreter)

        result.parts = split(diff)
        # every finder reads every part; when one is cut short, the next finder takes over
        work = [
            ([a, *[b for b in finders if b.label != a.label][:1]], part)
            for a in finders for part in _tasks(result.parts)
        ]
        progress(f"{len(work)} session(s) at work on {len(diff.splitlines())} diff lines")
        with ThreadPoolExecutor(min(len(work), SESSIONS)) as pool:
            lists = list(pool.map(
                lambda n: runner.find(f"finder{n + 1}", *work[n]), range(len(work))
            ))
        runner.preparing.result()
        if all(found is None for found in lists):
            ended = True
            raise InvestigationError("; ".join(result.problems))
        result.findings.extend(f for found in lists for f in found or [])

        progress(f"replaying {len(result.findings)} finding(s), {REPLAYS} times on each side")
        with ThreadPoolExecutor(3) as pool:
            replayed = list(pool.map(runner.replay, result.findings))
        result.problems += [
            f"{f.id}: the replay was cut off at the time limit"
            for f, whole in zip(result.findings, replayed, strict=True) if not whole
        ]
        _sort(result, {(a["file"], a["text"]) for a in answers if a["text"]})
        for name, group in _named(result).items():
            for number, f in enumerate(group, 1):
                (record / _file(name, number, f)).write_text(f.script, encoding="utf-8")
        ended = True
        return result
    finally:
        background.shutdown()
        if last and any(step.keep for step in tools.steps) and (change / "base").is_dir():
            remove(last.tree)
            (change / "base").rename(last.tree)
        held.close()
        remove(change)
        result.elapsed_s = round(time.monotonic() - started, 1)
        result.cpu_s = round(_cpu_s() - cpu_before, 1)
        if ended:
            _store(record / "investigation.json", as_json(result))
            Ledger(repo).append({
                "kind": "investigation", "schema": SCHEMA, "task_id": result.task_id,
                "base_sha": base_sha, "head_sha": head_sha, "elapsed_s": result.elapsed_s,
                "cpu_s": result.cpu_s, "resumed": resumed, "findings": len(result.findings),
                "valid": sum(f.valid for f in result.findings), "bugs": len(result.bugs),
                "questions": len(result.questions), "minor": len(result.minor),
                "answered": len(result.answered), "roles": result.roles,
                "problems": result.problems,
            })
        os.close(lock)


def _sort(result: Investigation, settled: set[tuple[str, str]]) -> None:
    """Every finding that replayed is a bug, a question or minor."""
    valid = [f for f in result.findings if f.valid]
    result.minor = [f.id for f in valid if f.severity != "major"]
    for group in by_cause([f for f in valid if f.severity == "major"]):
        if group[0].basis != "changed":
            result.bugs.append([f.id for f in group])
            continue
        asked = [f for f in group if (f.file, f.text) not in settled]
        result.answered += [f.id for f in group if f not in asked]
        if asked:
            result.questions.append([f.id for f in asked])


def _named(result: Investigation) -> dict[str, list[Finding]]:
    """The findings by the name under which their scripts are kept."""
    groups = {
        "bug": result.bugs, "question": result.questions, "minor": [[f] for f in result.minor],
    }
    return {
        f"{kind}-{number}": [result.finding(name) for name in group]
        for kind, listed in groups.items() for number, group in enumerate(listed, 1)
    }


def _file(name: str, number: int, finding: Finding) -> str:
    return f"{name}{f'-{number}' if number > 1 else ''}{finding.ending}"


def _commands(repo: Path, python: Interpreter | None, tools: Toolchains) -> dict[str, str]:
    """What runs a script on the checked out tree, from its root."""
    commands = {
        # its imports are looked up from the place where it lies
        ending: f"cp {{}} repro{ending} && {program} repro{ending}" if ending != ".sh"
        else f"{program} {{}}"
        for ending, program in tools.runs.items()
    }
    if python is None:
        return commands
    local = local_interpreter(repo)
    roots = [root or "." for root in python.roots if (repo / root).is_dir()]
    if local and Interpreter.inspect(local).packages == python.packages:
        program = str(Path(local).relative_to(repo))
    else:
        program, roots = python.program, [*roots, python.packages]
    path = shlex.quote(":".join(roots))
    return commands | {".py": f"PYTHONPATH={path} {shlex.quote(program)} {{}}"}


def as_json(result: Investigation) -> dict[str, Any]:
    return {"schema": SCHEMA, **asdict(result), "complete": result.complete, "certified": False}


def _count(number: int, name: str) -> str:
    return f"{number} {name}{'' if number == 1 else 's'}"


def render(result: Investigation) -> str:
    """Bugs, then what only the maintainer can decide, then a line for each smaller finding."""
    home = f".attest/investigations/{result.task_id}"
    named = _named(result)

    def entry(name: str, headline: str) -> list[str]:
        first, *others = named[name]
        command = result.commands[first.ending]
        return [
            f"{name.rsplit('-', 1)[1]}. {headline}",
            f"   {first.file}:{first.line}",
            f"   {first.claim}",
            f"   Happens with: {first.trigger}",
            f"   Fails with: {(_last_line(first.failure) or '(no output)')[:300]}",
            *([f"   Promised in {first.source}: {first.quote}"] if first.quote else []),
            f"   Reproduce: {command.replace('{}', f'{home}/{_file(name, 1, first)}')}",
            *(f"   Same cause: {f.title} ({_file(name, n, f)})" for n, f in enumerate(others, 2)),
        ]

    lines = []
    for title, kind, listed in (
        ("BUGS", "bug", result.bugs), ("YOUR DECISION", "question", result.questions)
    ):
        if listed:
            lines += [f"{title} ({len(listed)})", ""]
        for number in range(1, len(listed) + 1):
            name = f"{kind}-{number}"
            first = named[name][0]
            lines += entry(name, first.title if kind == "bug" else _question(first))
            if kind == "question":
                lines += [f"   If it is: attest investigate --intended {number}"]
            lines += [""]
    counts = [_count(len(result.bugs), "bug"), _count(len(result.questions), "question")]
    if result.minor:
        lines += [f"SMALLER ({len(result.minor)}), with their scripts in {home}", ""]
        for name, (small, *_) in named.items():
            if name.startswith("minor-"):
                lines += [f"{small.file}:{small.line}: {small.title} ({_file(name, 1, small)})"]
        lines += [""]
        counts.append(f"{len(result.minor)} smaller")
    since = " since it went on" if result.resumed else ""
    lines += [f"{', '.join(counts)}. {result.elapsed_s / 60:.1f} min{since}."]
    if not result.complete:
        lines += ["NOT FINISHED:", *(f"  {problem}" for problem in result.problems)]
    return "\n".join(lines)
