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
    group_alerts,
    investigate,
    read_findings,
    render,
)
from attest.review.sandbox import Interpreter, Sandbox

# The scripted agent plays every role. As a finder it hands in one real regression, one script that
# fails in the same way on base, one that head passes and one defect in a function that base lacks.
# As a judge it answers with what MODEL names, and then weighs what is left; "light" gives no weight
# to anything, "picks" none to the function that base lacks, "half" and "doubts" just enough of it,
# "less" one too little. "harmless" says that nobody is hurt, and still gives a high weight.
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
elif "weigh" in task.splitlines()[0]:
    findings = json.loads(pathlib.Path("findings.json").read_text())
    assert not any("report" in str(f) for f in findings)  # it is not told what the judges said
    light = {"light": ("regression", "new"), "picks": ("new",)}.get(model, ())
    weights = [{"id": f["id"], "basis": "written", "file": "head/lib.py",
                "quote": "def half(n):  return" if model != "invents" else "half() is exact",
                "against": None, "close": "Works as " + model + " wants.",
                "repair": 10 if f["kind"] in light else
                {"over": 101, "less": 59, "half": 60, "doubts": 60}.get(model, 90)}
               for f in findings]
    pathlib.Path("weights.json").write_text(json.dumps(weights if model != "skips" else []))
else:
    while model == "waits" and os.path.exists("/opt/agent/hold"):
        time.sleep(0.1)
    findings = json.loads(pathlib.Path("findings.json").read_text())
    answers = dict.fromkeys(["reproduced", "supported", "expected_right", "caused", "unintended",
                             "harm", "report"], True)
    if model in ("supported", "caused", "doubts"):
        answers["caused" if model == "caused" else "supported"] = answers["report"] = False
    if model == "harmless":
        answers["harm"] = answers["report"] = False
    verdicts = [{"id": f["id"], **answers, "group": f["kind"], "objection": "",
                 "impact": "major", "correction": "only odd numbers", "reason": ""}
                for f in findings]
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


@pytest.mark.parametrize("judges, alerts, listed", [
    (["yes", "supported"], 2, 0), (["supported", "supported"], 2, 0), (["yes", "caused"], 2, 0),
    (["caused", "caused"], 0, 0), (["yes", "light"], 0, 2), (["supported", "light"], 0, 0),
    (["yes", "picks"], 1, 1), (["yes", "half"], 2, 0), (["yes", "less"], 0, 2),
    (["yes", "doubts"], 2, 0), (["half", "half"], 2, 0), (["half", "doubts"], 0, 2),
    (["yes", "harmless"], 2, 0), (["harmless", "harmless"], 0, 2),
])
def test_the_judges_settle_the_facts_and_the_weights_decide(
    repo: Path, judges: list[str], alerts: int, listed: int
) -> None:
    result = run(repo, ["yes"], judges)
    assert result.complete and (len(result.alerts), len(result.unsure)) == (alerts, listed)
    weighed = {"weigh1", "weigh2"} & {r["role"] for r in result.roles}
    assert len(weighed) == (0 if judges == ["caused", "caused"] else 2)
    first, text = result.finding("finder1-1"), render(result)
    given = {"light": 10, "less": 59, "half": 60, "doubts": 60}
    assert first.weight == (sum(given.get(j, 90) for j in judges) / 2 if weighed else None)
    if listed:
        assert text.index("Not alerts") < text.index("new.py")


@pytest.mark.parametrize("judges, listed", [
    (["yes", "omit"], 0), (["crash", "yes"], 0), (["yes", "skips"], 2), (["yes", "over"], 2),
])
def test_a_judge_without_a_usable_answer_leaves_no_alert_and_says_so(
    repo: Path, judges: list[str], listed: int
) -> None:
    result = run(repo, ["yes"], judges)
    assert result.alerts == [] and "INCOMPLETE REVIEW" in render(result)
    assert len(result.unsure) == listed  # both had said yes


def test_the_first_judge_also_fills_the_seat_of_one_that_was_refused(repo: Path) -> None:
    result = run(repo, ["yes"], ["yes", "crash"])
    assert len(result.alerts) == 2 and result.complete
    ends = {r["role"]: r["exit"] for r in result.roles if r["role"].endswith(("2", "2-2"))}
    assert ends == {"judge2": 7, "judge2-2": 0, "weigh2": 7, "weigh2-2": 0}
    assert [v["judge"] for v in result.finding("finder1-1").weights] == ["weigh1", "weigh2"]


def test_an_alert_shows_the_text_it_rests_on_only_when_that_is_in_the_tree(repo: Path) -> None:
    text = render(run(repo, ["yes"], ["yes", "invents"]))
    assert "Rests on head/lib.py: def half(n): return" in text and "is exact" not in text
    assert "Against it: Works as" in text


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
    assert [r["role"] for r in result.roles][:3] == ["finder1", "judge1", "judge2"]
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


def test_the_limit_of_findings_takes_the_minor_ones_first(tmp_path: Path) -> None:
    (tmp_path / "f.py").write_text("x")
    entry = {"title": "t", "claim": "c", "file": "lib.py", "line": 1, "trigger": "x",
             "script": "f.py"}
    many = [entry | {"severity": "minor"}] * 30 + [entry | {"severity": "major"}] * 30
    (tmp_path / "findings.json").write_text(json.dumps(many))
    findings, dropped = read_findings(tmp_path, "f")
    assert [f.id for f in findings] == [f"f-{n}" for n in [*range(1, 11), *range(31, 61)]]
    assert len(dropped) == 20 and all("over the limit" in line for line in dropped)


def test_a_review_without_a_working_finder_is_an_error(repo: Path) -> None:
    with pytest.raises(InvestigationError, match="exit code 7: refused by the service"):
        run(repo, ["crash"], ["yes", "yes"])


def test_a_group_named_by_either_judge_makes_one_alert() -> None:
    def finding(name: str, *groups: int) -> Finding:
        verdicts = [{"group": group, "impact": "minor", "harm": True} for group in groups]
        return Finding(name, "f", name, "c", "lib.py", 1, "t", "minor", "x", verdicts=verdicts)

    found = [finding("a", 1, 1), finding("b", 1, 2), finding("c", 2, 2), finding("d", 3, 3)]
    assert group_alerts(found) == [["a", "b", "c"], ["d"]]
    found[2].weights = [{"repair": 80}, {"repair": 60}]  # the clearest speaks for its group
    assert group_alerts(found) == [["c", "a", "b"], ["d"]]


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
