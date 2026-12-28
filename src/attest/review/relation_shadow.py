"""Compare pairs across revisions outside the certification and publication paths.

One input per interpreter. Twelve accepted observations are required to report
lost agreement. No new model calls, no raw return values in the ledger, and no
attempt to classify intent. An unobserved call never counts as an agreement.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from attest.execution.backends import select_backend
from attest.execution.controller import ExecutorAdapter
from attest.review.callback_pairs import Callback, callback_pairs, callback_sites
from attest.review.candidates import StoredCandidate
from attest.review.client_pairs import Window, from_clients, windows
from attest.review.config import resolve_review_policy
from attest.review.diffs import parse_diff, resolve_merge_base
from attest.review.executor import (
    RUN_DIR_NAME,
    ExecutionOutcome,
    ExecutionResult,
    ExecutorLimits,
    ReproSpec,
    execute_repro,
)
from attest.review.generator_pairs import generator_pairs
from attest.review.ledger import Ledger, redact_known_secrets
from attest.review.position_pairs import position_pairs
from attest.review.probe import (
    MARKER,
    PROBE_TEST_NAME,
    Observation,
    parse_observation,
    probe_test_body,
)
from attest.review.relations import CallPair, pairs_for_change
from attest.review.schema import Finding
from attest.review.state_pairs import StatePair, StateSite, state_pairs, state_sites
from attest.review.workdir import work_root

SCHEMA = "attest.relation-shadow.v1"
REPEATS = 3
MAX_PAIRS = 2
MAX_FILES = 40
MAX_SOURCE = 400_000


class Unobserved(Exception):
    """A fixed, source-free ledger reason."""


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        check=True,
        timeout=30,
    ).stdout


@contextmanager
def _revision(repo: Path, sha: str) -> Iterator[Path]:
    # The build context copier follows links. Refuse such trees before the
    # controller reads a source file or writes a generated test in the checkout.
    entries = _git(repo, "ls-tree", "-r", "-z", sha).split(b"\0")
    if any(entry.startswith((b"120000 ", b"160000 ")) for entry in entries):
        raise Unobserved("unsupported_tree")
    root = work_root(repo)
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as parent:
        tree = Path(parent) / "tree"
        _git(repo, "worktree", "add", "--detach", str(tree), sha)
        try:
            if (tree / RUN_DIR_NAME).exists():
                raise Unobserved("reserved_test_path")
            yield tree
        finally:
            _git(repo, "worktree", "remove", "--force", str(tree))


def _plan(
    repo: Path,
    base: str,
    head: str,
    *,
    clients: list[Window] | None = None,
    callbacks: list[Callback] | None = None,
    states: list[StateSite] | None = None,
) -> tuple[list[CallPair], int, int]:
    text = _git(
        repo,
        "diff",
        "--no-color",
        "--no-ext-diff",
        "--no-renames",
        "--no-textconv",
        "-U0",
        base,
        head,
        "--",
        "*.py",
    ).decode("utf-8", "replace")
    diff = parse_diff(text)
    paths = sorted(diff.added_lines.keys() - diff.new_files)
    pairs: list[CallPair] = []
    skipped = max(0, len(paths) - MAX_FILES)
    for path in paths[:MAX_FILES]:
        sources = [_git(repo, "cat-file", "blob", f"{sha}:{path}") for sha in (base, head)]
        if any(len(source) > MAX_SOURCE for source in sources):
            skipped += 1
            continue
        previous, current = (source.decode("utf-8", "replace") for source in sources)
        pairs.extend(pairs_for_change(path, previous, current, diff.added_lines[path]))
        if clients is not None:
            clients.extend(windows(path, previous, current, diff.added_lines[path]))
        if callbacks is not None:
            callbacks.extend(callback_sites(path, previous, current, diff.added_lines[path]))
        if states is not None:
            states.extend(state_sites(path, previous, current, diff.added_lines[path]))
    # New examples must not displace an existing experiment under MAX_PAIRS.
    pairs.sort(key=lambda p: p.family == "iterator")
    return pairs, len(paths), skipped


def _read(run: ExecutionResult, body: range, digest: str) -> Observation:
    # probe_test_body raises AssertionError on purpose. Only that failure's
    # marker is an observation. An arbitrary stdout line is insufficient.
    if (
        run.outcome != ExecutionOutcome.REPRODUCED
        or run.exit_code != 1
        or run.collected_count != 1
        or run.skipped_count
        or run.xfailed_count
        or run.test_node != f"test_repro.py::{PROBE_TEST_NAME}"
        or not run.network_blocked
        or not run.fresh_state
        or run.import_origins
        or run.contained_attempts
        or run.test_file_digest != digest
    ):
        raise Unobserved("incomplete_run")
    if not any(line in body for line in run.executed_lines):
        raise Unobserved("missed_function")
    if not re.fullmatch(rf"AssertionError: {MARKER} [A-Za-z0-9+/=]+", run.failure_message):
        raise Unobserved("missing_marker")
    try:
        observation = parse_observation(run.failure_message)
    except (TypeError, RecursionError):
        raise Unobserved("unusable_observation") from None
    if (
        observation is None
        or not observation.detail
        or observation.kind not in {"value", "exception"}
    ):
        raise Unobserved("unusable_observation")
    return observation


def _label(observation: Observation) -> str:
    if observation.kind == "value":
        return "value"
    if observation.detail in {
        "ValueError",
        "TypeError",
        "KeyError",
        "IndexError",
        "OverflowError",
        "AttributeError",
        "ZeroDivisionError",
    }:
        return observation.detail
    return "exception"


@dataclass
class _Experiment:
    repo: Path
    task_id: str
    adapter: ExecutorAdapter
    limits: ExecutorLimits
    deadline: float
    clock: Callable[[], float]

    def _repeat(
        self,
        candidate: StoredCandidate,
        pair: CallPair,
        side: str,
        arm: int,
        sha: str,
        tree: Path,
        spec: ReproSpec,
        row: dict[str, Any],
    ) -> tuple[Observation, frozenset[int]]:
        body = pair.base_body if side == "base" else pair.head_body
        observations = set()
        reached: set[int] = set(pair.changed)
        for index in range(REPEATS):
            remaining = self.deadline - self.clock()
            if remaining <= 0:
                raise Unobserved("deadline")
            timeout = min(self.limits.wall_timeout_s, remaining)
            run = execute_repro(
                self.repo,
                candidate,
                spec,
                replace(self.limits, wall_timeout_s=timeout),
                tree=tree,
                node=PROBE_TEST_NAME,
                revision_sha=sha,
                run_label=f"relation-{side}-{arm}-{index}",
                adapter=self.adapter,
                contained_attempt_voids=True,
            )
            row["runs"] += 1
            observations.add(_read(run, body, row["test_digests"][arm]))
            context = {
                "environment": run.environment_digest,
                "interpreter": run.interpreter_version,
                "profile": run.executor_profile,
                "executor": run.executor_digest,
            }
            if not all(context.values()) or row.setdefault("context", context) != context:
                raise Unobserved("environment_drift")
            reached.intersection_update(run.executed_lines)
        if len(observations) != 1:
            raise Unobserved("unstable")
        return observations.pop(), frozenset(reached)

    def measure(
        self,
        pair: CallPair,
        revisions: tuple[tuple[str, Path], tuple[str, Path]],
    ) -> dict[str, Any]:
        specs = [ReproSpec(probe_test_body(pair.probe(arm))) for arm in (0, 1)]
        row: dict[str, Any] = {
            "path": pair.path,
            "symbol": pair.symbol,
            "line": pair.changed[0],
            "family": pair.family,
            "basis": pair.basis,
            # Repository examples may contain private literals. Persist only test digests.
            "calls": []
            if pair.basis
            in {
                "base_example",
                "base_client",
                "base_position",
                "base_callback",
                "base_copy",
                "base_generator",
            }
            else list(pair.calls),
            "runs": 0,
            "test_digests": [hashlib.sha256(s.test_body.encode()).hexdigest() for s in specs],
        }
        # execute_repro needs an anchor. This ephemeral candidate never enters
        # the store, ranking, verifier or any calibration denominator.
        anchor = Finding(f"{SCHEMA} {pair.symbol}", pair.path, pair.changed[0], "", "")
        candidate = StoredCandidate(self.task_id, anchor, 0.0, "shadow", 0.0)
        try:
            baseline: Observation | None = None
            for side, (sha, tree) in zip(("base", "head"), revisions, strict=True):
                inputs = [
                    self._repeat(candidate, pair, side, arm, sha, tree, spec, row)
                    for arm, spec in enumerate(specs)
                ]
                row[side] = [_label(item) for item, _ in inputs]
                (left, _), (right, _) = inputs
                if isinstance(pair, StatePair) and left != Observation("value", repr(pair.flag)):
                    raise Unobserved("option_not_observed")
                if side == "base":
                    if left.kind != "value" or left != right:
                        raise Unobserved("no_base_agreement")
                    baseline = left
                    continue
                # The control call may take an unchanged branch. Require a
                # *changed outcome* to exercise the edit on every repeat.
                row["executed_change"] = [bool(lines) for _, lines in inputs]
                bound = [lines for item, lines in inputs if item != baseline or left == right]
                reached = sorted(set().union(*bound))
                if not reached:
                    raise Unobserved("missed_change")
                row["line"] = reached[0]
                if left.kind == right.kind == "exception":
                    raise Unobserved("both_raised")
                row["outcome"] = "agreement" if left == right else "lost_agreement"
        except Unobserved as exc:
            row.update(outcome="deferred", reason=str(exc))
        return row


def run_relation_shadow(
    repo: Path,
    *,
    task_id: str,
    base_sha: str,
    head_sha: str,
    limits: ExecutorLimits,
    deadline: float,
    ledger: Ledger,
    clock: Callable[[], float] = time.monotonic,
    adapter: ExecutorAdapter | None = None,
) -> dict[str, Any]:
    """One bounded record per review, including empty, partial and unavailable runs."""
    observations: list[dict[str, Any]] = []
    record: dict[str, Any] = {
        "kind": "relation_shadow",
        "schema_version": SCHEMA,
        "task_id": task_id,
        "base_sha": base_sha,
        "head_sha": head_sha,
        "observations": observations,
        "repeats": REPEATS,
        "eligible_pairs": None,
        "pair_cap": MAX_PAIRS,
    }
    try:
        if not all(re.fullmatch("[0-9a-f]{40}", sha) for sha in (base_sha, head_sha)):
            raise Unobserved("unresolved_revisions")
        base = resolve_merge_base(repo, base_sha, head_sha)
        if not base or base == head_sha:
            raise Unobserved("no_distinct_merge_base")
        record["base_sha"] = base
        if clock() >= deadline:
            raise Unobserved("deadline")
        if not resolve_review_policy(repo, base, None).config.enabled:
            raise Unobserved("disabled")
        clients: list[Window] = []
        callbacks: list[Callback] = []
        states: list[StateSite] = []
        pairs, files, skipped = _plan(
            repo, base, head_sha, clients=clients, callbacks=callbacks, states=states
        )
        record.update(eligible_pairs=len(pairs), files=files, skipped_files=skipped)
        if not pairs and not clients and not callbacks and not states:
            raise Unobserved("no_supported_pair")
        with _revision(repo, base) as old:
            if clients and len(pairs) < MAX_PAIRS:
                more, clipped, unreadable = from_clients(old, clients, pairs)
                pairs.extend(more)
                if len(pairs) < MAX_PAIRS:
                    extra, limited, missed = position_pairs(old, clients, MAX_PAIRS - len(pairs))
                    pairs.extend(extra)
                    clipped |= limited
                    unreadable += missed
                record.update(
                    eligible_pairs=len(pairs), client_clipped=clipped, client_unreadable=unreadable
                )
            if callbacks and len(pairs) < MAX_PAIRS:
                callback, clipped, unreadable = callback_pairs(old, callbacks)
                pairs.extend(callback)
                record.update(
                    eligible_pairs=len(pairs),
                    callback_clipped=clipped,
                    callback_unreadable=unreadable,
                )
            if states and len(pairs) < MAX_PAIRS:
                copies, clipped, unreadable = state_pairs(old, states)
                pairs.extend(copies)
                record.update(
                    eligible_pairs=len(pairs), copy_clipped=clipped, copy_unreadable=unreadable
                )
            if clients and len(pairs) < MAX_PAIRS:
                lazy, clipped, unreadable = generator_pairs(old, clients, MAX_PAIRS - len(pairs))
                if lazy or clipped or unreadable:
                    pairs.extend(lazy)
                    record.update(
                        eligible_pairs=len(pairs),
                        generator_clipped=clipped,
                        generator_unreadable=unreadable,
                    )
            if not pairs:
                raise Unobserved("no_supported_pair")
            if clock() >= deadline:
                raise Unobserved("deadline")
            with _revision(repo, head_sha) as new:
                if adapter is None:
                    # Never fall back to running a newly discovered call on the host.
                    adapter = select_backend(
                        new,
                        production=True,
                        remaining_s=max(0.0, deadline - clock()),
                    ).adapter
                if adapter is None:
                    raise Unobserved("backend_unavailable")
                record["executor_profile"] = adapter.profile
                experiment = _Experiment(repo, task_id, adapter, limits, deadline, clock)
                for pair in pairs[:MAX_PAIRS]:
                    observations.append(experiment.measure(pair, ((base, old), (head_sha, new))))
    except Unobserved as exc:
        record["reason"] = str(exc)
    except (OSError, subprocess.SubprocessError, RuntimeError, ValueError):
        record["reason"] = "infrastructure"
    record["lost_agreement"] = sum(r["outcome"] == "lost_agreement" for r in observations)
    record["deferred"] = sum(r["outcome"] == "deferred" for r in observations)
    eligible = record["eligible_pairs"]
    record["unattempted"] = None if eligible is None else eligible - len(observations)
    ledger.append_durable(record)
    return redact_known_secrets(record)
