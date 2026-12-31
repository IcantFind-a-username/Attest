"""The agent-led review, end to end, with a scripted agent in the place of a model."""

from __future__ import annotations

import json
import multiprocessing
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from attest.review import agents, investigation
from attest.review.agents import Agent, AgentUnavailable
from attest.review.investigation import (
    Finding,
    Investigation,
    InvestigationError,
    intended,
    investigate,
    read_findings,
    render,
    replay,
)
from attest.review.sandbox import (
    RUN_TIMEOUT_S,
    Interpreter,
    RunResult,
    Sandbox,
    SandboxUnavailable,
)
from attest.review.toolchains import plan

# The scripted agent hands in one real regression with a second effect of its cause, one script that
# fails in the same way on base, one that head passes, one defect in a function that base lacks, two
# changes of behavior of which it cannot tell whether they are wanted (the second one rests on a
# sentence that nobody wrote), and a minor defect. MODEL says how its session goes.
AGENT = '''\
#!/usr/bin/python3
import json, os, pathlib, subprocess, sys, time
model = sys.argv[1]
task = pathlib.Path("TASK.md").read_text()
seen = {"task": task[task.index("## This machine"):],
        "home": sorted(os.listdir("/home")), "root": sorted(os.listdir("/")),
        "intended": pathlib.Path("/change/intended.txt").read_text(),
        "early": not os.path.exists("/change/prepared.txt")}
pathlib.Path("seen.json").write_text(json.dumps(seen))
if model == "crash":
    print(json.dumps({"type": "error", "message": "refused by the service"}))
    sys.exit(7)
if model == "shell":
    script = 'got=$(sh ./greet.sh); test "$got" = "hi one" || { echo "greets with $got"; exit 1; }'
    pathlib.Path("greets.sh").write_text(script)
    done = [subprocess.run([sys.executable, "run.py", side, *rest]).returncode
            for side, rest in (("base", ["greets.sh"]), ("head", ["--", "sh", "greet.sh"]))]
    assert done == [0, 0], done
    pathlib.Path("findings.json").write_text(json.dumps([{
        "title": "greets.sh", "claim": "The name is gone.", "file": "greet.sh", "line": 1,
        "trigger": "sh greet.sh", "severity": "major", "script": "greets.sh", "basis": "broken"}]))
    sys.exit()
while model == "waits" and os.path.exists("/opt/agent/hold"):
    time.sleep(0.1)
half = "from lib import half\\n"
lines = pathlib.Path("/change/head/lib.py").read_text().splitlines()
written = {"basis": "written", "source": "head/lib.py", "quote": "def half(n):  return"}
asks = {"basis": "changed", "question": "half(5) gave 2.5 and gives 2. Is that intended?"}
invented = {"basis": "written", "source": "head/lib.py", "quote": "half() is exact"}
third = "from lib import third\\nassert third(6) == 2\\nassert third(4) > 1, third(4)\\n"
items = [
    ("real.py", half + "assert half(3) == 1.5, half(3)\\n", written | {"cause": "floor"}),
    ("both.py", "raise SystemExit(1)\\n", written),
    ("fine.py", "import lib\\n", written),
    ("new.py", third, {"basis": "broken"}),
    ("same.py", half + "assert half(-1) == -.5\\n", written | {"cause": "Floor "}),
    ("asks.py", half + "assert half(5) == 2.5\\n", asks | {"line": lines.index("def half(n):")+1}),
    ("invented.py", half + "assert half(7) == 3.5\\n", invented | {"line": 6}),
    ("minor.py", half + "assert half(9) == 4.5\\n", written | {"severity": "minor"}),
]
if model == "slow":
    items.append(("slow.py", "import time\\ntime.sleep(60)\\n", written))
for name, text, _ in items:
    pathlib.Path(name).write_text(text)
exits = [subprocess.run([sys.executable, "run.py", side, "real.py"]).returncode
         for side in ("base", "head")]
assert exits == [0, 1], exits
pathlib.Path("findings.json").write_text(json.dumps([
    {"title": name, "claim": "half() lost the fraction", "file": "lib.py", "line": 2,
     "trigger": "half(3)", "severity": "major", "script": name, **more}
    for name, _, more in items]))
print(json.dumps({"usage": {"input_tokens": 5}}))
if model == "cut":
    print(json.dumps({"type": "error", "message": "cut short by the service"}))
    sys.exit(1)
'''


def git(repo: Path, *args: str) -> str:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    return subprocess.run(
        ["git", "-C", str(repo), *identity, *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    if shutil.which("bwrap") is None or subprocess.run(
        ["bwrap", "--unshare-all", "--ro-bind", "/", "/", "true"], capture_output=True
    ).returncode:
        pytest.skip("bwrap cannot create a namespace here")
    monkeypatch.setenv("ATTEST_WORK_ROOT", str(tmp_path))
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    third = "\n\ndef third(n):\n    return n // 3\n"
    for body, more in (("n / 2", ""), ("n // 2", third)):
        (repo / "lib.py").write_text(f"def half(n):\n    return {body}\n{more}")
        git(repo, "add", "lib.py")
        git(repo, "commit", "-qm", f"half is {body}")
    return repo


def agent(tmp_path: Path, model: str) -> Agent:
    root = tmp_path / "program"
    root.mkdir(exist_ok=True)
    (root / "agent").write_text(AGENT)
    (root / "agent").chmod(0o755)
    (root / "login").write_text("{}")
    return Agent("scripted", root / "agent", root, model, "", root / "login", "login", ("{model}",))


def run(
    repo: Path, *finders: str, setup: str = "", python: Callable[[], Interpreter] | None = None
) -> Investigation:
    base, head = git(repo, "rev-parse", "HEAD^"), git(repo, "rev-parse", "HEAD")
    tools = plan(*investigation.files(repo, base, head), setup)
    return investigate(
        repo, base_sha=base, head_sha=head, finders=[agent(repo.parent, m) for m in finders],
        interpreter=python or (Interpreter.inspect(sys.executable) if tools.python else None),
        tools=tools, timeout_s=120,
    )


def change(repo: Path, message: str, files: dict[str, str]) -> None:
    for name, text in files.items():
        (repo / name).write_text(text)
        git(repo, "add", name)
    git(repo, "commit", "-qm", message)


def test_what_a_replay_shows_is_a_bug_or_a_question_and_nothing_is_cut(repo: Path) -> None:
    result = run(repo, "yes")

    replays = {f.title: (f.replay, f.valid) for f in result.findings}
    assert replays["real.py"] == ({"base": [0, 0, 0], "head": [1, 1, 1]}, True)
    assert not replays["both.py"][1] and not replays["fine.py"][1]
    assert replays["new.py"] == ({"base": [1, 1, 1], "head": [1, 1, 1]}, True)
    new = result.finding("finder1-4")
    assert (new.kind, new.failure.splitlines()[-1]) == ("new", "AssertionError: 1")
    assert "cannot import name 'third'" in new.base_failure
    # one entry per cause, the widest first; a quote that is not in the tree proves nothing
    assert result.bugs == [["finder1-1", "finder1-5"], ["finder1-4"]]
    assert result.questions == [["finder1-6"], ["finder1-7"]]
    assert result.minor == ["finder1-8"] and result.complete

    record = repo / ".attest" / "investigations" / result.task_id
    seen = json.loads((record / "finder1" / "seen.json").read_text())
    assert seen["home"] == ["agent"] and "change" in seen["root"]
    assert not {"root", "srv", "var"} & set(seen["root"])
    row = json.loads((repo / ".attest" / "ledger.jsonl").read_text().splitlines()[-1])
    assert (row["kind"], row["valid"], row["bugs"], row["questions"]) == ("investigation", 6, 2, 2)
    assert 0 < result.cpu_s == row["cpu_s"]  # what the review costs on any machine
    assert not list(repo.parent.glob("**/base"))  # the exported trees are gone


def test_the_report_says_what_breaks_and_the_printed_command_shows_it(repo: Path) -> None:
    text = render(run(repo, "yes"))
    bugs, rest = text.split("YOUR DECISION")
    questions, smaller = rest.split("SMALLER (1)")
    assert bugs.startswith("BUGS (2)") and "1. real.py\n   lib.py:2" in bugs
    assert "Fails with: AssertionError: 1" in bugs and "Same cause: same.py" in bugs
    assert "Promised in head/lib.py: def half(n): return" in bugs and "is exact" not in text
    assert "1. half(5) gave 2.5 and gives 2. Is that intended?" in questions
    assert "2. invented.py: is that intended?" in questions
    assert "attest investigate --intended 1" in questions and "minor.py" not in questions
    assert "\nlib.py:2: minor.py (minor-1.py)\n" in smaller  # one line and no more
    assert "2 bugs, 2 questions, 1 smaller" in text
    commands = [line.split(": ", 1)[1] for line in text.splitlines() if "Reproduce: " in line]
    ends = [subprocess.run(command, shell=True, cwd=repo, capture_output=True, text=True)
            for command in commands]
    assert [done.returncode for done in ends] == [1] * 4 and "half(3)" in ends[0].stderr


def test_a_change_without_python_is_reviewed_with_its_own_programs(repo: Path) -> None:
    change(repo, "greets", {"greet.sh": "echo hi $(cat name)\n"})
    change(repo, "greets nobody", {"greet.sh": "echo hi\n"})
    result = run(repo, "shell", setup="echo one > name")
    assert result.complete, result.problems
    assert [(f.replay, f.failure) for f in result.findings] == [
        ({"base": [0, 0, 0], "head": [1, 1, 1]}, "greets with hi")]
    seen = repo / ".attest" / "investigations" / result.task_id / "finder1" / "seen.json"
    task = json.loads(seen.read_text())["task"]
    assert "- `.sh` runs with `bash`" in task and "`.py`" not in task
    assert "- prepared in both trees: the setup command" in task
    command = next(line for line in render(result).splitlines() if "Reproduce: " in line)
    done = subprocess.run(command.split(": ", 1)[1], shell=True, cwd=repo, capture_output=True)
    assert (done.returncode, done.stdout) == (1, b"greets with hi\n")

    result = run(repo, "shell", setup="echo one > name; echo no such package; false")
    assert result.problems[0] == "the setup command failed on base and head: no such package"
    assert "NOT FINISHED" in render(result)


def test_the_finder_reads_while_the_programs_are_still_being_prepared(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(investigation, "HEAD_START_S", 0.1)

    def python() -> Interpreter:
        time.sleep(2)
        return Interpreter.inspect(sys.executable)

    result = run(repo, "yes", python=python, setup="echo ready && exit 3")
    assert len(result.bugs) == 2  # its scripts waited for the interpreter
    assert result.problems == ["the setup command failed on base and head: ready"]
    assert result.commands[".py"].startswith("PYTHONPATH=")
    [seen] = (repo / ".attest" / "investigations").glob("*/finder1/seen.json")
    told = json.loads(seen.read_text())
    assert told["early"] and "/change/prepared.txt" in told["task"]
    assert "`.py` runs with `python`" in told["task"]


def test_a_review_ends_at_once_when_nothing_of_the_change_can_be_run(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(investigation, "HEAD_START_S", 0.1)

    def python() -> Interpreter:
        time.sleep(1)
        raise SandboxUnavailable("no such package")

    started = time.monotonic()
    with pytest.raises(SandboxUnavailable, match="no such package"):
        (repo.parent / "program").mkdir()
        (repo.parent / "program" / "hold").touch()
        run(repo, "waits", python=python)
    assert time.monotonic() - started < 30
    assert not list(repo.glob(".attest/investigations/*/finder1.json"))  # to be done again


def test_a_large_change_is_shared_out_and_nothing_of_it_is_left_over(repo: Path) -> None:
    names = ["lib.py", *(f"m{number}.py" for number in range(6))]
    git(repo, "reset", "-q", "--soft", "HEAD^")
    change(repo, "half and six more", dict.fromkeys(names[1:], "x = 1\n" * 200))
    result = run(repo, "yes")
    assert len(result.parts) == 3 and sorted(sum(result.parts, [])) == names
    record = repo / ".attest" / "investigations" / result.task_id
    tasks = [(record / f"finder{n}" / "TASK.md").read_text() for n in range(1, 5)]
    shares = [task.split("## Your part")[1] for task in tasks]
    for part, share in zip(result.parts, shares, strict=False):
        assert "4 reviewers" in share and [n for n in names if f"- {n}\n" in share] == part
    assert "what none of them sees alone" in shares[3] and all(n in shares[3] for n in names)
    assert {f.finder for f in result.findings} == {f"finder{n}" for n in range(1, 5)}
    assert not (record / "finder5").exists()


def test_a_question_that_was_answered_is_not_asked_again(repo: Path) -> None:
    run(repo, "yes")
    asked = intended(repo, 1)
    assert asked == "half(5) gave 2.5 and gives 2. Is that intended?"
    with pytest.raises(InvestigationError, match="no question 3"):
        intended(repo, 3)
    text = (repo / "lib.py").read_text()
    (repo / "lib.py").write_text("# the line that it asked about moves\n" + text)
    git(repo, "commit", "-qa", "--amend", "-m", "one line more")
    result = run(repo, "yes")
    seen = repo / ".attest" / "investigations" / result.task_id / "finder1" / "seen.json"
    assert "half(5) gave 2.5" in json.loads(seen.read_text())["intended"]
    assert result.questions == [["finder1-7"]] and len(result.bugs) == 2


def test_a_replay_that_is_cut_off_is_a_gap_and_not_silence(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(investigation, "REPLAY_TIMEOUT_S", 4)
    result = run(repo, "slow")
    slow = [f for f in result.findings if f.title == "slow.py"]
    assert [f.replay for f in slow] == [{"base": [124]}]  # not tried again after the first cut
    assert [p.split(":")[0] for p in result.problems] == [f.id for f in slow]
    assert result.bugs and not result.complete and "NOT FINISHED" in render(result)


def test_a_replay_may_take_longer_than_a_run_of_the_finder() -> None:
    limits = []

    def script(side: str, source: str, ending: str, timeout_s: float) -> RunResult:
        limits.append(timeout_s)
        return RunResult(int(side == "head"), side)

    finding = SimpleNamespace(script="", ending=".sh", replay={})
    # the finder ran its script beside warm caches, and the replays compete with one another
    assert replay(cast(Sandbox, SimpleNamespace(script=script)), cast(Finding, finding))
    assert finding.valid and min(limits) > RUN_TIMEOUT_S


def test_a_stopped_review_goes_on_from_its_finished_sessions_and_replays(repo: Path) -> None:
    hold = repo.parent / "program" / "hold"
    agent(repo.parent, "yes")
    hold.touch()
    child = multiprocessing.get_context("fork").Process(
        target=run, args=(repo, "yes", "waits"), daemon=True)
    child.start()
    records = repo / ".attest" / "investigations"
    deadline = time.monotonic() + 60
    while not (done := list(records.glob("*/finder1.json"))) and time.monotonic() < deadline:
        time.sleep(0.1)
    started = {name: (done[0].parent / name).stat().st_mtime_ns for name in ("finder1", "finder2")}
    child.kill()
    child.join()
    hold.unlink()

    other = run(repo, "yes")  # another finder: another review
    result = run(repo, "yes", "waits")
    assert (other.resumed, result.resumed) == (False, True)
    assert result.task_id == done[0].parent.name and result.complete
    # what two finders say of one line is one entry
    assert [group[0] for group in result.bugs] == ["finder1-1"]
    again = {name for name, at in started.items()
             if (done[0].parent / name).stat().st_mtime_ns != at}
    assert again == {"finder2"} and not list(repo.parent.glob("**/base"))
    assert not run(repo, "yes", "waits").resumed  # a finished one is not gone on with


def test_another_agent_goes_on_when_a_finder_is_refused_or_cut_short(repo: Path) -> None:
    result = run(repo, "yes", "crash")
    ends = {r["role"]: (r["exit"], r["error"]) for r in result.roles}
    assert ends["finder2"] == (7, "refused by the service") and ends["finder2-2"] == (0, "")
    assert result.bugs and result.complete
    result = run(repo, "cut", "yes")
    names = {f.id.rsplit("-", 1)[0] for f in result.findings}
    assert names == {"finder1", "finder1-2", "finder2"}
    assert result.complete and len({f.id for f in result.findings}) == len(result.findings)
    result = run(repo, "cut", "crash")  # nobody finishes: found, but not whole
    assert result.bugs and not result.complete


def test_the_limit_of_findings_takes_the_minor_ones_first(tmp_path: Path) -> None:
    (tmp_path / "f.py").write_text("x")
    entry = {"title": "t", "claim": "c", "file": "lib.py", "line": 1, "trigger": "x",
             "script": "f.py", "basis": "broken"}
    many = [entry | {"severity": "minor"}] * 30 + [entry | {"severity": "major"}] * 30
    (tmp_path / "findings.json").write_text(json.dumps(many))
    findings, dropped = read_findings(tmp_path, "f", tmp_path)
    assert [f.id for f in findings] == [f"f-{n}" for n in [*range(1, 11), *range(31, 61)]]
    assert len(dropped) == 20 and all("over the limit" in line for line in dropped)


def test_a_review_without_a_working_finder_is_an_error(repo: Path) -> None:
    with pytest.raises(InvestigationError, match="exit code 7: refused by the service"):
        run(repo, "crash")


def token_agent(tmp_path: Path, minutes: float) -> Agent:
    given = replace(
        agent(tmp_path, "yes"), login_target="", login_env="TOKEN", login_token=("o", "access"),
        login_expiry=("o", "until"), env=(("QUIET", "1"),),
    )
    until = (time.time() + minutes * 60) * 1000
    given.login.write_text(json.dumps({"o": {"access": "a1", "renew": "r1", "until": until}}))
    return given


def test_a_token_login_shows_the_program_the_token_and_not_the_renewal_key(tmp_path: Path) -> None:
    given = token_agent(tmp_path, 10)
    assert given.environment() == {"HOME": "/home/agent", "PATH": "/usr/bin:/bin",
                                   "LANG": "C.UTF-8", "QUIET": "1", "TOKEN": "a1"}
    command = " ".join(given.command(tmp_path, "p", {}, tmp_path))
    assert "a1" not in command and str(given.login) not in command


def test_a_session_whose_token_was_revoked_by_a_renewal_elsewhere_starts_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    given, work, queue = token_agent(tmp_path, 10), tmp_path / "work", tmp_path / "queue"
    for path in (work, queue):
        path.mkdir()
    given.program.write_text('#!/bin/sh\necho $TOKEN >> used\ntest $TOKEN = $1\n')
    monkeypatch.setattr(  # the login changes while the first session runs
        Agent, "_token", lambda _: ("a2" if (work / "used").exists() else "a1", 9999.0))
    said: list[str] = []
    ended = replace(given, model="a2").run(work, "p", {}, queue, tmp_path / "log", 60, said.append)
    assert (ended.exit_code, (work / "used").read_text()) == (0, "a1\na2\n")
    assert said == ["the login of scripted was renewed elsewhere during a session"]
    # a session that fails with the login still the same is not repeated
    assert replace(given, model="no").run(work, "p", {}, queue, tmp_path / "log", 60).exit_code
    assert (work / "used").read_text() == "a1\na2\na2\n"


def test_a_session_does_not_wait_for_a_login_that_lasts_long_enough_for_most(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    given, work, queue = token_agent(tmp_path, 10), tmp_path / "work", tmp_path / "queue"
    for path in (work, queue):
        path.mkdir()
    given.program.write_text('#!/bin/sh\necho $TOKEN >> used\ntest $TOKEN = a2\n')

    def token(_: Agent) -> tuple[str, float]:  # it runs out while the first session runs
        if (work / "renewed").exists():
            return "a2", 28800.0
        return "a1", 0.0 if (work / "used").exists() else 700.0

    def renew(self: Agent, needed_s: float, progress: object) -> None:
        if self._token()[1] < needed_s:
            (work / "renewed").touch()

    monkeypatch.setattr(Agent, "_token", token)
    monkeypatch.setattr(Agent, "await_login", renew)
    said: list[str] = []
    ended = given.run(work, "p", {}, queue, tmp_path / "log", 3600, said.append)
    assert (ended.exit_code, (work / "used").read_text()) == (0, "a1\na2\n")
    assert said == ["the login of scripted ran out during a session"]


def test_a_session_waits_until_the_login_can_be_renewed_and_outlasts_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    given = token_agent(tmp_path, 10)
    later = json.dumps({"o": {"access": "a2", "until": (time.time() + 30000) * 1000}})
    given.program.write_text(f"#!/bin/sh\ntest $1 = hello && echo '{later}' > {given.login}\n")
    clock, slept = time.time, [0.0]
    said: list[str] = []
    # not the functions of the module itself: subprocess sleeps while it waits, too
    monkeypatch.setattr(agents, "time", SimpleNamespace(
        time=lambda: clock() + sum(slept), sleep=slept.append))
    given.await_login(300, said.append)
    assert (slept, said) == ([0.0], [])  # long enough
    with pytest.raises(AgentUnavailable, match="log in again"):
        given.await_login(3600, said.append)  # this program has no way to renew it
    assert 355 < sum(slept) < 365 and "ends in 10 min" in said[0]
    given = replace(given, renew=("hello",))
    given.await_login(3600, said.append)
    assert given.environment()["TOKEN"] == "a2" and sum(slept) < 365
