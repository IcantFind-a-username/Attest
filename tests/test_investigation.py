"""The agent-led review, end to end, with a scripted agent in the place of a model."""

from __future__ import annotations

import json
import multiprocessing
import shutil
import subprocess
import sys
import time
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

from attest.review import agents, investigation
from attest.review.agents import Agent, AgentUnavailable
from attest.review.investigation import (
    Finding,
    Investigation,
    InvestigationError,
    alarming,
    group_alerts,
    investigate,
    render,
)
from attest.review.sandbox import Interpreter, Sandbox

# The scripted agent plays both roles. As a finder it hands in one real regression, one script that
# fails in the same way on base, one that head passes and one defect in a function that base lacks.
# As a judge it answers with what MODEL names; "learns" and "doubts" change it in the second round.
AGENT = '''\
#!/usr/bin/python3
import json, os, pathlib, subprocess, sys, time
model = sys.argv[1]
seen = {"home": sorted(os.listdir("/home")), "root": sorted(os.listdir("/"))}
pathlib.Path("seen.json").write_text(json.dumps(seen))
task = pathlib.Path("TASK.md").read_text()
if model == "crash":
    print(json.dumps({"type": "error", "message": "refused by the service"}))
    sys.exit(7)
if "finder" in task.splitlines()[0]:
    scripts = {
        "real.py": "from lib import half\\nassert half(3) == 1.5, half(3)\\n",
        "both.py": "raise SystemExit(1)\\n",
        "fine.py": "import lib\\n",
        "new.py": "from lib import third\\nassert third(6) == 2\\nassert third(4) > 1, third(4)\\n",
    }
    if model == "slow":
        scripts["slow.py"] = "import time\\ntime.sleep(60)\\n"
    for name, text in scripts.items():
        pathlib.Path(name).write_text(text)
    exits = [subprocess.run([sys.executable, "run.py", side, [*scripts][0]]).returncode
             for side in ("base", "head")]
    assert exits == [0, 1], exits
    pathlib.Path("findings.json").write_text(json.dumps([
        {"title": name, "claim": "half() lost the fraction", "file": "lib.py", "line": 2,
         "trigger": "half(3)", "severity": "major", "script": name} for name in scripts]))
else:
    while model == "waits" and os.path.exists("/opt/agent/hold"):
        time.sleep(0.1)
    findings = json.loads(pathlib.Path("findings.json").read_text())
    again = "your_verdict" in findings[0]
    yes = model not in ("no", "doubts" if again else "learns")
    answers = dict.fromkeys(["reproduced", "supported", "expected_right", "caused", "unintended",
                             "harm", "report"], True)
    answers["supported"] = answers["report"] = yes
    verdicts = [{"id": f["id"], **answers, "group": f["kind"], "objection": "",
                 "impact": "rare" if model == "rare" else "major",
                 "correction": "only odd numbers", "reason": ""} for f in findings]
    pathlib.Path("verdicts.json").write_text(json.dumps(verdicts if model != "omit" else []))
print(json.dumps({"usage": {"input_tokens": 5}}))
if model == "cut" and "finder" in task.splitlines()[0]:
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


def run(repo: Path, finders: list[str], judges: list[str]) -> Investigation:
    return investigate(
        repo, base_sha=git(repo, "rev-parse", "HEAD^"), head_sha=git(repo, "rev-parse", "HEAD"),
        finders=[agent(repo.parent, m) for m in finders],
        judges=[agent(repo.parent, m) for m in judges],
        interpreter=Interpreter.inspect(sys.executable), timeout_s=120,
    )


def test_only_the_replayed_and_endorsed_finding_is_reported(repo: Path) -> None:
    result = run(repo, ["yes", "yes"], ["yes", "yes"])

    replays = {f.title: (f.replay, f.valid) for f in result.findings if f.finder == "finder1"}
    assert replays["real.py"] == ({"base": [0, 0, 0], "head": [1, 1, 1]}, True)
    assert not replays["both.py"][1] and not replays["fine.py"][1]
    assert replays["new.py"] == ({"base": [1, 1, 1], "head": [1, 1, 1]}, True)
    new = result.finding("finder1-4")
    assert (new.kind, new.failure.splitlines()[-1]) == ("new", "AssertionError: 1")
    assert "cannot import name 'third'" in new.base_failure
    assert result.alerts == [["finder1-1", "finder2-1"], ["finder1-4", "finder2-4"]]
    assert result.complete and "1. [major, regression] real.py" in render(result)

    record = repo / ".attest" / "investigations" / result.task_id
    assert "Head says: AssertionError: 1" in render(result)
    assert "Correction: only odd numbers" in render(result)
    assert "half(3) == 1.5" in (record / "alert-1.py").read_text()
    seen = json.loads((record / "finder1" / "seen.json").read_text())
    assert seen["home"] == ["agent"] and "change" in seen["root"]
    assert not {"root", "srv", "var"} & set(seen["root"])
    row = json.loads((repo / ".attest" / "ledger.jsonl").read_text().splitlines()[-1])
    assert (row["kind"], row["valid"], row["alerts"]) == ("investigation", 4, 2)
    assert not list(repo.parent.glob("**/base"))  # the exported trees are gone


@pytest.mark.parametrize("second", ["no", "omit", "crash"])
def test_one_judge_is_enough_to_hold_a_finding_back(repo: Path, second: str) -> None:
    result = run(repo, ["yes"], ["yes", second])
    assert result.alerts == []
    assert result.complete is (second == "no")
    assert ("INCOMPLETE REVIEW" in render(result)) is (second != "no")


@pytest.mark.parametrize("judges, alerts", [
    (["yes", "learns"], 2), (["yes", "no"], 0), (["doubts", "learns"], 0),
    (["learns", "learns"], 0),
])
def test_judges_who_differ_judge_once_more_and_must_still_agree(
    repo: Path, judges: list[str], alerts: int
) -> None:
    result = run(repo, ["yes"], judges)
    assert result.complete and len(result.alerts) == alerts
    differ = judges != ["learns", "learns"]  # both said no: nothing to settle
    assert ("judge2-again" in {r["role"] for r in result.roles}) is differ
    first = result.finding("finder1-1")
    assert [v["report"] for v in first.blind_verdicts] == ([True, False] if differ else [])
    if differ:
        seen = repo / ".attest" / "investigations" / result.task_id / "judge2-again"
        item = json.loads((seen / "findings.json").read_text())[0]
        assert item["your_verdict"]["report"] is False
        assert [v["report"] for v in item["other_verdicts"]] == [True]


def test_a_replay_that_is_cut_off_is_a_gap_and_not_silence(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(investigation, "Sandbox", partial(Sandbox, timeout_s=4))
    result = run(repo, ["slow"], ["yes", "yes"])
    slow = [f for f in result.findings if f.title == "slow.py"]
    assert [f.replay for f in slow] == [{"base": [124]}]  # not tried again after the first cut
    assert [p.split(":")[0] for p in result.problems] == [f.id for f in slow]
    assert result.alerts and not result.complete


def test_a_stopped_review_goes_on_from_its_finished_sessions_and_replays(repo: Path) -> None:
    hold = repo.parent / "program" / "hold"
    agent(repo.parent, "yes")
    hold.touch()
    child = multiprocessing.get_context("fork").Process(
        target=run, args=(repo, ["yes"], ["yes", "waits"]), daemon=True)
    child.start()
    records = repo / ".attest" / "investigations"
    deadline = time.monotonic() + 60
    while not (done := list(records.glob("*/judge1.json"))) and time.monotonic() < deadline:
        time.sleep(0.1)
    started = {name: (done[0].parent / name).stat().st_mtime_ns
               for name in ("finder1", "judge1", "judge2", "replays/finder1-1.json")}
    child.kill()
    child.join()
    hold.unlink()

    other = run(repo, ["yes"], ["yes", "yes"])  # other judges: another review
    result = run(repo, ["yes"], ["yes", "waits"])
    assert (other.resumed, result.resumed) == (False, True)
    assert result.task_id == done[0].parent.name and result.complete and len(result.alerts) == 2
    assert [r["role"] for r in result.roles] == ["finder1", "judge1", "judge2"]
    again = {name for name, at in started.items()
             if (done[0].parent / name).stat().st_mtime_ns != at}
    assert again == {"judge2"} and not list(repo.parent.glob("**/base"))
    assert not run(repo, ["yes"], ["yes", "waits"]).resumed  # a finished one is not gone on with


def test_another_agent_takes_the_place_of_a_finder_that_was_refused(repo: Path) -> None:
    result = run(repo, ["yes", "crash"], ["yes", "yes"])
    assert len(result.alerts) == 2 and result.complete
    ends = {r["role"]: (r["exit"], r["error"]) for r in result.roles}
    assert ends["finder2"] == (7, "refused by the service") and ends["finder2-2"] == (0, "")


def test_another_agent_goes_on_when_a_finder_is_cut_short_and_its_list_is_kept(repo: Path) -> None:
    result = run(repo, ["cut", "yes"], ["yes", "yes"])
    names = {f.id.rsplit("-", 1)[0] for f in result.findings}
    assert names == {"finder1", "finder1-2", "finder2"}
    assert result.complete and len({f.id for f in result.findings}) == len(result.findings)
    result = run(repo, ["cut", "crash"], ["yes", "yes"])  # nobody finishes: found, but not whole
    assert len(result.alerts) == 2 and not result.complete


def test_a_review_without_a_working_finder_is_an_error(repo: Path) -> None:
    with pytest.raises(InvestigationError, match="exit code 7: refused by the service"):
        run(repo, ["crash"], ["yes", "yes"])


def test_a_group_named_by_either_judge_makes_one_alert() -> None:
    def finding(name: str, *groups: int) -> Finding:
        verdicts = [{"group": group, "impact": "minor"} for group in groups]
        return Finding(name, "f", name, "c", "lib.py", 1, "t", "minor", "x", verdicts=verdicts)

    found = [finding("a", 1, 1), finding("b", 1, 2), finding("c", 2, 2), finding("d", 3, 3)]
    assert group_alerts(found) == [["a", "b", "c"], ["d"]]


@pytest.mark.parametrize("finders, impacts, alert", [
    (["finder1"], ("minor", "major"), True),
    (["finder1"], ("rare", "minor"), False),
    (["finder1"], ("rare", "rare"), False),
    (["finder1", "finder1"], ("rare", "rare"), False),
    (["finder1", "finder1-2"], ("rare", "rare"), True),
    (["finder1", "finder2-2"], ("rare", "rare"), True),
])
def test_what_a_judge_calls_rare_needs_two_sessions(
    finders: list[str], impacts: tuple[str, str], alert: bool
) -> None:
    assert alarming([
        Finding(f"{name}-1", name, "t", "c", "lib.py", 1, "t", "minor", "x",
                verdicts=[{"impact": impact} for impact in impacts]) for name in finders
    ]) is alert


def test_a_rare_finding_of_one_finder_is_listed_and_is_no_alert(repo: Path) -> None:
    result = run(repo, ["yes"], ["rare", "rare"])
    assert (result.alerts, result.unsure) == ([], [["finder1-1"], ["finder1-4"]])
    text = render(result)
    assert "0 alert(s) from" in text and text.index("Not alerts") < text.index("real.py")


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
