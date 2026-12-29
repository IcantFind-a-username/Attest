"""Agent-led review of one committed change: find, replay, judge, report.

Finders search the change with full access to both trees. This process, not a model, replays each
script three times per side. Two judges who do not see each other then try to break what is left.
Where they differ, each judges once more with the other's reasons at hand. A finding is reported
only when the replay is clean and every judge endorses it on every question.

The result is reproduced and reviewed. It is not certified: it carries no receipt, and nothing in
this module posts to a pull request.
"""

from __future__ import annotations

import json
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
from attest.review.workdir import work_root

SCHEMA = "attest.investigation.v2"
REPLAYS = 3
MAX_FINDINGS_PER_FINDER = 40
QUESTIONS = ("reproduced", "supported", "expected_right", "caused", "unintended", "harm")
IMPACTS = ("major", "minor", "rare")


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
    # what the judges said before they saw each other's reasons, when they differed
    blind_verdicts: list[dict[str, Any]] = field(default_factory=list)
    endorsed: bool = False

    @property
    def impact(self) -> str:
        """The lowest impact any judge gave."""
        given = [IMPACTS.index(v["impact"]) for v in self.verdicts]
        return IMPACTS[max(given)] if given else self.severity


@dataclass
class Investigation:
    task_id: str
    base_sha: str
    head_sha: str
    findings: list[Finding] = field(default_factory=list)
    # finding ids by root cause, the clearest first
    alerts: list[list[str]] = field(default_factory=list)
    # endorsed as well, but with too little behind them for an alert
    unsure: list[list[str]] = field(default_factory=list)
    roles: list[dict[str, Any]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    elapsed_s: float = 0.0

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
    items = _load_list(workspace / "findings.json")
    for number, item in enumerate(items, 1):
        try:
            if number > MAX_FINDINGS_PER_FINDER:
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


def read_verdicts(workspace: Path, expected: Sequence[str]) -> dict[str, dict[str, Any]]:
    """One well-formed verdict per finding, or an error: a judge cannot pass by omission."""
    verdicts: dict[str, dict[str, Any]] = {}
    for item in _load_list(workspace / "verdicts.json"):
        name = str(item.get("id"))
        if name in verdicts or name not in expected:
            raise ValueError(f"an unexpected or repeated verdict for {name}")
        if any(type(item.get(key)) is not bool for key in (*QUESTIONS, "report")):
            raise ValueError(f"an incomplete verdict for {name}")
        if item.get("impact") not in IMPACTS:
            raise ValueError(f"no impact for {name}")
        verdicts[name] = item
    if missing := set(expected) - set(verdicts):
        raise ValueError(f"no verdict for {', '.join(sorted(missing))}")
    return verdicts


def endorsed(verdict: dict[str, Any]) -> bool:
    return verdict["report"] is True and all(verdict[key] is True for key in QUESTIONS)


def group_alerts(findings: Sequence[Finding]) -> list[list[str]]:
    """One alert per root cause. Findings that any judge put in one group are one alert, which
    lists all of them, so a wrong grouping hides no finding."""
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
        sorted(group, key=lambda f: (IMPACTS.index(f.impact), len(f.script)))
        for group in groups.values()
    ]
    ranked.sort(key=lambda group: IMPACTS.index(group[0].impact))
    return [[f.id for f in group] for group in ranked]


def alarming(group: Sequence[Finding]) -> bool:
    """Whether an endorsed group is worth an alert: two sessions came upon it, or no judge calls
    the finding rare. An agent that goes on for a cut one starts anew, so it is a session too."""
    realistic = any(all(v["impact"] != "rare" for v in f.verdicts) for f in group)
    return realistic or len({f.finder for f in group}) > 1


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
        workspace = self.record / name
        workspace.mkdir(parents=True)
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
        self.result.roles.append({
            "role": name, "agent": agent.label, "exit": run.exit_code, "tokens": run.tokens,
            "elapsed_s": round(run.elapsed_s, 1), "error": run.error,
        })
        return workspace, run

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

    def judge(
        self, name: str, agent: Agent, findings: Sequence[Finding], again: bool
    ) -> dict[str, dict[str, Any]] | None:
        task, listed = _prompt("judge.md"), []
        for f in findings:
            listed.append({
                "id": f.id, "kind": f.kind, "title": f.title, "claim": f.claim, "file": f.file,
                "line": f.line, "trigger": f.trigger, "script": f"{f.id}.py",
                "head_output": f.failure, "base_output": f.base_failure,
            })
            if again:
                listed[-1]["your_verdict"] = next(v for v in f.verdicts if v["judge"] == name)
                listed[-1]["other_verdicts"] = [v for v in f.verdicts if v["judge"] != name]
        if again:
            task += _prompt("judge-again.md")
        place = f"{name}-again" if again else name
        workspace, run = self.role(place, agent, task, {
            "findings.json": json.dumps(listed, ensure_ascii=False, indent=1),
            **{f"{f.id}.py": f.script for f in findings},
        })
        self.result.problems += self.trouble(place, run)
        try:
            return read_verdicts(workspace, [f.id for f in findings])
        except (OSError, ValueError) as exc:
            self.result.problems.append(f"{place}: no usable result: {exc}")
            return None

    def rule(
        self, judges: Sequence[Agent], findings: Sequence[Finding], again: bool = False
    ) -> bool:
        """Every judge answers on every finding. A finding is endorsed when all of them say yes.
        A round in which a judge gave no usable result endorses nothing."""
        names = [f"judge{n}" for n in range(1, len(judges) + 1)]
        with ThreadPoolExecutor(len(judges)) as pool:
            answers = dict(zip(names, pool.map(
                lambda name, agent: self.judge(name, agent, findings, again), names, judges
            ), strict=True))
        given = {name: verdicts for name, verdicts in answers.items() if verdicts is not None}
        whole = len(given) == len(judges)
        if again and not whole:
            return False  # the blind verdicts stand
        for finding in findings:
            blind = {v["judge"]: v for v in finding.verdicts}
            finding.blind_verdicts = finding.verdicts
            finding.verdicts = [
                # group numbers mean something only within one session: the first one's stay
                {**verdicts[finding.id], "judge": name,
                 **({"group": blind[name].get("group")} if again else {})}
                for name, verdicts in given.items()
            ]
            finding.endorsed = whole and all(map(endorsed, finding.verdicts))
        return whole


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
    result = Investigation(
        make_task_id(f"{base_sha}:{head_sha}"), base_sha, head_sha, problems=[*interpreter.gaps]
    )
    record = repo / ".attest" / "investigations" / result.task_id
    record.mkdir(parents=True)
    change = work_root(repo) / "investigation" / result.task_id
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
            raise InvestigationError("; ".join(result.problems))
        result.findings.extend(f for found in lists for f in found or [])

        progress(f"replaying {len(result.findings)} finding(s), {REPLAYS} times on each side")
        with ThreadPoolExecutor(3) as pool:
            ended = list(pool.map(lambda f: replay(runner.sandbox, f), result.findings))
        result.problems += [
            f"{f.id}: the replay was cut off at the time limit"
            for f, whole in zip(result.findings, ended, strict=True) if not whole
        ]
        valid = [f for f in result.findings if f.valid]
        if valid:
            progress(f"{len(judges)} judges at work on {len(valid)} reproduced finding(s)")
            whole = runner.rule(judges, valid)
            split = [f for f in valid if not f.endorsed and any(map(endorsed, f.verdicts))]
            if whole and split:
                progress(f"the judges differ on {len(split)} finding(s) and judge them once more")
                runner.rule(judges, split, again=True)
        for group in group_alerts([f for f in valid if f.endorsed]):
            sure = alarming([result.finding(name) for name in group])
            (result.alerts if sure else result.unsure).append(group)
        for number, group in enumerate(result.alerts, 1):
            script = result.finding(group[0]).script
            (record / f"alert-{number}.py").write_text(script, encoding="utf-8")
        return result
    finally:
        shutil.rmtree(change, ignore_errors=True)
        result.elapsed_s = round(time.monotonic() - started, 1)
        (record / "investigation.json").write_text(
            json.dumps(as_json(result), ensure_ascii=False, indent=1), encoding="utf-8"
        )
        Ledger(repo).append({
            "kind": "investigation", "schema": SCHEMA, "task_id": result.task_id,
            "base_sha": base_sha, "head_sha": head_sha, "elapsed_s": result.elapsed_s,
            "findings": len(result.findings), "valid": sum(f.valid for f in result.findings),
            "alerts": len(result.alerts), "unsure": len(result.unsure),
            "roles": result.roles, "problems": result.problems,
        })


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
            f"   Reproduce: python .attest/investigations/{result.task_id}/alert-{number}.py",
            *(f"   Correction: {text}" for v in first.verdicts if (text := v.get("correction"))),
            *(f"   Same cause: {other.title}" for other in others),
            "",
        ]
    if result.unsure:
        lines += ["Not alerts: only one session came upon them, and a judge calls them rare:"]
        lines += [
            f"  [{f.impact}, {f.kind}] {f.file}:{f.line} {f.title} ({f.id})"
            for f in (result.finding(group[0]) for group in result.unsure)
        ] + [""]
    invalid = sum(not f.valid for f in result.findings)
    held = sum(f.valid and not f.endorsed for f in result.findings)
    lines += [
        f"{len(result.alerts)} alert(s) from {len(result.findings)} finding(s): {invalid} did not "
        f"replay, {held} held back by a judge. {result.elapsed_s / 60:.1f} min.",
        "Reproduced by execution and endorsed by every judge; not certified.",
    ]
    if not result.complete:
        lines += ["INCOMPLETE REVIEW:", *(f"  {problem}" for problem in result.problems)]
    return "\n".join(lines)
