"""Agent-led review of one committed change: find, replay, judge, weigh, report.

Finders search the change with full access to both trees. This process, not a model, replays each
script three times per side. Two judges who do not see each other then try to break what is left.
In a fresh session that does not know the verdicts, each of them weighs how many of 100 maintainers
would want the repair. A finding is an alert when the replay is clean, neither a fact nor the harm
is denied by all judges, and every judge gives it enough weight; the mean has to be higher when a
judge would not report it.

A review that is stopped leaves its finished sessions and replays behind. The same command goes on
from there: what has ended is never done again, whatever it said.

The result is reproduced and reviewed. It is not certified: it carries no receipt, and nothing in
this module posts to a pull request.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from attest.review.agents import Agent, AgentRun
from attest.review.ledger import Ledger
from attest.review.run import make_task_id
from attest.review.sandbox import (
    MAX_SCRIPT_BYTES,
    Interpreter,
    RunResult,
    Sandbox,
    broker,
    export_tree,
)

SCHEMA = "attest.investigation.v3"
REPLAYS = 3
MAX_FINDINGS_PER_FINDER = 40
QUESTIONS = ("reproduced", "supported", "expected_right", "caused", "unintended", "harm")
# What a judge can settle by running code. The other questions ask what the project means.
FACTS = ("reproduced", "caused")
IMPACTS = ("major", "minor", "rare")
BASES = ("written", "broken", "changed")
# Of 100 maintainers, from every judge: one does not make up for another who expects many to close
# it. The second one is the mean for a finding that a judge would not report: a "no" to one of the
# questions does not end it, but it has to weigh more.
LEAST_WEIGHT, LEAST_MEAN_DISPUTED = 60, 75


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
    kind: str = "regression"  # or "new": wrong behavior that base did not have yet
    replay: dict[str, list[int]] = field(default_factory=dict)
    failure: str = ""
    base_failure: str = ""  # only for the kind "new"
    valid: bool = False
    verdicts: list[dict[str, Any]] = field(default_factory=list)
    endorsed: bool = False
    weights: list[dict[str, Any]] = field(default_factory=list)

    @property
    def impact(self) -> str:
        """The lowest impact any judge gave."""
        given = [IMPACTS.index(v["impact"]) for v in self.verdicts]
        return IMPACTS[max(given)] if given else self.severity

    @property
    def weight(self) -> float | None:
        """How many of 100 maintainers would want the repair, on the mean of the judges."""
        given = [w["repair"] for w in self.weights]
        return sum(given) / len(given) if given else None

    @property
    def alarming(self) -> bool:
        if self.weight is None or not any(v["harm"] for v in self.verdicts):
            return False
        each = all(w["repair"] >= LEAST_WEIGHT for w in self.weights)
        return each and (self.endorsed or self.weight >= LEAST_MEAN_DISPUTED)


@dataclass
class Investigation:
    task_id: str
    base_sha: str
    head_sha: str
    findings: list[Finding] = field(default_factory=list)
    # finding ids by root cause, the clearest first
    alerts: list[list[str]] = field(default_factory=list)
    # endorsed by every judge or of some weight, but not enough for an alert
    unsure: list[list[str]] = field(default_factory=list)
    roles: list[dict[str, Any]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    elapsed_s: float = 0.0
    resumed: bool = False  # a stopped review that went on; elapsed_s counts from there

    @property
    def complete(self) -> bool:
        return not self.problems

    def finding(self, finding_id: str) -> Finding:
        return next(f for f in self.findings if f.id == finding_id)


def _git_text(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True)
    return done.stdout.decode("utf-8", errors="replace")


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


def read_findings(workspace: Path, finder: str) -> tuple[list[Finding], list[str]]:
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
            texts = {key: str(item[key]).strip() for key in ("title", "claim", "file", "trigger")}
            if not all(texts[key] for key in ("title", "claim", "file")):
                raise ValueError("an empty field")
            findings.append(Finding(
                id=f"{finder}-{number}", finder=finder, line=int(item["line"]),
                severity="major" if item["severity"] == "major" else "minor",
                script=script.read_text(encoding="utf-8"), title=texts["title"],
                claim=texts["claim"], file=texts["file"], trigger=texts["trigger"],
            ))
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
            done.append(sandbox.script(side, finding.script))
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


def _one_each(path: Path, expected: Sequence[str]) -> dict[str, dict[str, Any]]:
    """One answer per finding, or an error: nothing passes by omission."""
    answers: dict[str, dict[str, Any]] = {}
    for item in _load_list(path):
        name = str(item.get("id"))
        if name in answers or name not in expected:
            raise ValueError(f"an unexpected or repeated answer for {name}")
        answers[name] = item
    if missing := set(expected) - set(answers):
        raise ValueError(f"no answer for {', '.join(sorted(missing))}")
    return answers


def read_verdicts(workspace: Path, expected: Sequence[str]) -> dict[str, dict[str, Any]]:
    verdicts = _one_each(workspace / "verdicts.json", expected)
    for name, item in verdicts.items():
        if any(type(item.get(key)) is not bool for key in (*QUESTIONS, "report")):
            raise ValueError(f"an incomplete verdict for {name}")
        if item.get("impact") not in IMPACTS:
            raise ValueError(f"no impact for {name}")
    return verdicts


def read_weights(
    workspace: Path, expected: Sequence[str], change: Path
) -> dict[str, dict[str, Any]]:
    weights = _one_each(workspace / "weights.json", expected)
    for name, item in weights.items():
        if type(item.get("repair")) is not int or not 0 <= item["repair"] <= 100:
            raise ValueError(f"no weight for {name}")
        if item.get("basis") not in BASES:
            raise ValueError(f"no basis for {name}")
        item["quoted"] = _quoted(change, str(item.get("file")), str(item.get("quote") or ""))
    return weights


def _quoted(change: Path, file: str, quote: str) -> bool:
    """Whether the quote stands in that file of the change, whatever the line breaks."""
    path = (change / file).resolve()
    if not quote.strip() or not path.is_relative_to(change.resolve()) or not path.is_file():
        return False
    return _one_line(quote) in _one_line(path.read_text(encoding="utf-8", errors="replace"))


def _one_line(text: str) -> str:
    return " ".join(text.split())


def endorsed(verdict: dict[str, Any]) -> bool:
    return verdict["report"] is True and all(verdict[key] is True for key in QUESTIONS)


def denied(finding: Finding) -> bool:
    """Whether all judges say that the script does not show it, or that base did it already."""
    return any(all(verdict[key] is False for verdict in finding.verdicts) for key in FACTS)


def group_alerts(findings: Sequence[Finding]) -> list[list[str]]:
    """One alert per root cause. Findings that any judge put in one group are one alert, which
    lists all of them, so a wrong grouping hides no finding. Of those that are an alert by
    themselves, the one with the most weight speaks for the others."""
    parent = {f.id: f.id for f in findings}

    def root(name: str) -> str:
        while parent[name] != name:
            name = parent[name]
        return name

    seen: dict[tuple[int, str], str] = {}
    for finding in findings:
        for judge, verdict in enumerate(finding.verdicts):
            if verdict.get("group") is None:
                continue
            first = seen.setdefault((judge, str(verdict["group"])), finding.id)
            parent[root(finding.id)] = root(first)
    groups: dict[str, list[Finding]] = {}
    for finding in findings:
        groups.setdefault(root(finding.id), []).append(finding)
    ranked = [
        sorted(group, key=lambda f: (
            not f.alarming, -(f.weight or 0), IMPACTS.index(f.impact), len(f.script)
        )) for group in groups.values()
    ]
    ranked.sort(key=lambda group: IMPACTS.index(group[0].impact))
    return [[f.id for f in group] for group in ranked]


class _Runner:
    """The shared state of one investigation: trees, records and the roles' workspaces."""

    def __init__(
        self, result: Investigation, record: Path, change: Path, sandbox: Sandbox,
        timeout_s: float, progress: Callable[[str], None],
    ) -> None:
        self.result, self.record, self.change = result, record, change
        self.sandbox, self.timeout_s, self.progress = sandbox, timeout_s, progress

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
            with broker(workspace, self.sandbox) as queue:
                run = agent.run(
                    workspace,
                    "Read TASK.md in the current directory and carry it out completely. "
                    f"You are stopped after {self.timeout_s / 60:.0f} minutes.",
                    {"/change": self.change}, queue, self.record / f"{name}.log", self.timeout_s,
                    self.progress,
                )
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

    def find(self, name: str, agents: Sequence[Agent]) -> list[Finding] | None:
        """What the first agent hands in. When its service ends the session, for example because it
        takes the change for an attack, the next agent reads the change as well, and what the first
        one had handed in is kept. None means that no agent handed in a list."""
        problems: list[str] = []
        found: list[Finding] | None = None
        for number, agent in enumerate(agents, 1):
            place = name if number == 1 else f"{name}-{number}"
            workspace, run = self.role(place, agent, _prompt("finder.md"), {})
            trouble = self.trouble(place, run)
            try:
                findings, dropped = read_findings(workspace, place)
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

    def ask(
        self, role: str, judges: Sequence[Agent], findings: Sequence[Finding],
        read: Callable[[Path, Sequence[str]], dict[str, dict[str, Any]]],
    ) -> dict[str, dict[str, dict[str, Any]]] | None:
        """What every judge answers on every finding, in sessions that do not see each other. When
        the service of another judge ends its session, the first one, the stricter, also fills that
        seat, in a session of its own. None when a seat gave no usable answer."""
        listed = [{
            "id": f.id, "kind": f.kind, "title": f.title, "claim": f.claim, "file": f.file,
            "line": f.line, "trigger": f.trigger, "script": f"{f.id}.py",
            "head_output": f.failure, "base_output": f.base_failure,
            **({"corrections": [text for v in f.verdicts if (text := v.get("correction"))]}
               if f.verdicts else {}),
        } for f in findings]
        files = {
            "findings.json": json.dumps(listed, ensure_ascii=False, indent=1),
            **{f"{f.id}.py": f.script for f in findings},
        }

        def answer(place: str, agent: Agent) -> dict[str, dict[str, Any]] | None:
            workspace, run = self.role(place, agent, _prompt(f"{role}.md"), files)
            trouble = self.trouble(place, run)
            try:
                values = read(workspace, [f.id for f in findings])
            except (OSError, ValueError) as exc:
                if trouble and not run.timed_out and agent is not judges[0]:
                    self.progress(f"{place}: {agent.label} did not finish")
                    return answer(f"{place}-2", judges[0])
                trouble.append(f"{place}: no usable result: {exc}")
                values = None
            self.result.problems += trouble
            return values

        names = [f"{role}{n}" for n in range(1, len(judges) + 1)]
        with ThreadPoolExecutor(len(judges)) as pool:
            answers = dict(zip(names, pool.map(answer, names, judges), strict=True))
        given = {name: values for name, values in answers.items() if values is not None}
        return given if len(given) == len(judges) else None

    def rule(self, judges: Sequence[Agent], findings: Sequence[Finding]) -> None:
        """A round in which a judge gave no usable answer endorses nothing and weighs nothing."""
        verdicts = self.ask("judge", judges, findings, read_verdicts)
        if verdicts is None:
            return
        for f in findings:
            f.verdicts = [{**given[f.id], "judge": name} for name, given in verdicts.items()]
            f.endorsed = all(map(endorsed, f.verdicts))
        findings = [f for f in findings if not denied(f)]
        if not findings:
            return
        self.progress(f"weighing {len(findings)} finding(s)")
        weights = self.ask(
            "weigh", judges, findings, lambda place, ids: read_weights(place, ids, self.change)
        )
        if weights is None:
            return
        for f in findings:
            f.weights = [{**given[f.id], "judge": name} for name, given in weights.items()]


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
    judges: Sequence[Agent],
    interpreter: Interpreter,
    timeout_s: float,
    progress: Callable[[str], None] = lambda _: None,
) -> Investigation:
    """Review ``base_sha..head_sha``. Raises when no finder produced a result."""
    if not finders or len(judges) < 2:
        raise InvestigationError("at least one finder and two judges are needed")
    started = time.monotonic()
    rules = [_prompt(name) for name in ("finder.md", "judge.md", "weigh.md")]
    rules.append(Path(__file__).read_text(encoding="utf-8"))
    record, lock, resumed = _open_record(repo, make_task_id(f"{base_sha}:{head_sha}"), {
        "base_sha": base_sha, "head_sha": head_sha, "timeout_s": timeout_s,
        "finders": [a.label for a in finders], "judges": [a.label for a in judges],
        "interpreter": asdict(interpreter),
        "rules": hashlib.sha256("\0".join(rules).encode()).hexdigest(),
    })
    result = Investigation(
        record.name, base_sha, head_sha, problems=[*interpreter.gaps], resumed=resumed
    )
    if resumed:
        progress(f"going on with the stopped review {record.name}")
    change = record / "change"
    shutil.rmtree(change, ignore_errors=True)
    ended = False
    try:
        for side, sha in (("base", base_sha), ("head", head_sha)):
            export_tree(repo, sha, change / side, interpreter)
        diff = _git_text(repo, "diff", "--no-color", "--no-ext-diff", base_sha, head_sha)
        title = _git_text(repo, "log", "--reverse", "--format=%B", f"{base_sha}..{head_sha}")
        (change / "change.diff").write_text(diff, encoding="utf-8")
        (change / "title.txt").write_text(title, encoding="utf-8")
        sandbox = Sandbox(change, interpreter)
        runner = _Runner(result, record, change, sandbox, timeout_s, progress)

        progress(f"{len(finders)} finder(s) at work on {len(diff.splitlines())} diff lines")
        agents = [[a, *[b for b in finders if b.label != a.label][:1]] for a in finders]
        names = [f"finder{n}" for n in range(1, len(finders) + 1)]
        with ThreadPoolExecutor(len(finders)) as pool:
            lists = list(pool.map(runner.find, names, agents))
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
        valid = [f for f in result.findings if f.valid]
        if valid:
            progress(f"{len(judges)} judges at work on {len(valid)} reproduced finding(s)")
            runner.rule(judges, valid)
        for group in group_alerts([
            f for f in valid if f.endorsed or (f.weight or 0) >= LEAST_WEIGHT
        ]):
            alert = result.finding(group[0]).alarming
            (result.alerts if alert else result.unsure).append(group)
        for number, group in enumerate(result.alerts, 1):
            script = result.finding(group[0]).script
            (record / f"alert-{number}.py").write_text(script, encoding="utf-8")
        ended = True
        return result
    finally:
        shutil.rmtree(change, ignore_errors=True)
        result.elapsed_s = round(time.monotonic() - started, 1)
        if ended:
            _store(record / "investigation.json", as_json(result))
            Ledger(repo).append({
                "kind": "investigation", "schema": SCHEMA, "task_id": result.task_id,
                "base_sha": base_sha, "head_sha": head_sha, "elapsed_s": result.elapsed_s,
                "resumed": resumed, "findings": len(result.findings),
                "valid": sum(f.valid for f in result.findings), "alerts": len(result.alerts),
                "unsure": len(result.unsure), "roles": result.roles, "problems": result.problems,
            })
        os.close(lock)


def as_json(result: Investigation) -> dict[str, Any]:
    return {"schema": SCHEMA, **asdict(result), "complete": result.complete}


def render(result: Investigation) -> str:
    lines = []
    for number, group in enumerate(result.alerts, 1):
        first, *others = [result.finding(name) for name in group]
        lines += [
            f"{number}. [{first.impact}, {first.kind}] {first.title}",
            f"   {first.file}:{first.line}",
            f"   {first.claim}",
            f"   Trigger: {first.trigger}",
            f"   Head says: {(_last_line(first.failure) or '(no output)')[:300]}",
            *[f"   Rests on {w['file']}: {_one_line(w['quote'])}" for w in first.weights
              if w["quoted"] and w["basis"] != "changed"][:1],
            f"   Against it: {min(first.weights, key=lambda w: w['repair']).get('close') or '-'}",
            f"   Reproduce: python .attest/investigations/{result.task_id}/alert-{number}.py",
            *(f"   Correction: {text}" for v in first.verdicts if (text := v.get("correction"))),
            *(f"   Same cause: {other.title}" for other in others),
            "",
        ]
    if result.unsure:
        lines += ["Not alerts: reproduced, but the judges do not agree that they need a repair:"]
        lines += [
            f"  [{f.impact}, {f.kind}] {f.file}:{f.line} {f.title} ({f.id})"
            for f in (result.finding(group[0]) for group in result.unsure)
        ] + [""]
    invalid = sum(not f.valid for f in result.findings)
    listed = sum(map(len, result.alerts + result.unsure))
    lines += [
        f"{len(result.alerts)} alert(s) from {len(result.findings)} finding(s): {invalid} did not "
        f"replay, {len(result.findings) - invalid - listed} held back by the judges. "
        f"{result.elapsed_s / 60:.1f} min"
        f"{' since it went on' if result.resumed else ''}.",
        "Reproduced by execution and weighed by every judge; not certified.",
    ]
    if not result.complete:
        lines += ["INCOMPLETE REVIEW:", *(f"  {problem}" for problem in result.problems)]
    return "\n".join(lines)
