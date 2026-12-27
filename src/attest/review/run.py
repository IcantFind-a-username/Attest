"""Reusable orchestration for one evidence-first review run."""

from __future__ import annotations

import hashlib
import subprocess
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

from attest.certification.types import CertifiedFinding
from attest.review.budget import Budget, BudgetExceeded, daily_spend
from attest.review.candidates import CandidateStore
from attest.review.channels import gate_feasibility
from attest.review.config import DISABLED_REASON, ReviewConfig, resolve_review_policy
from attest.review.diffs import git_diff
from attest.review.eligibility import classify_finding, executor_unavailable_reason
from attest.review.finding_evidence import FindingEvidence
from attest.review.gate import GateOutcome, GateResult, apply_gate, evaluate_finding
from attest.review.history import (
    HISTORY_LOOKBACK_COMMITS,
    HISTORY_SIGNAL_SCHEMA_VERSION,
    inspect_history_signal,
)
from attest.review.ledger import REVIEW_AUTHORITY_RANKING, Ledger
from attest.review.planner import package_block_report, plan_review
from attest.review.proposer import Provider, budget_shortfall_note, propose_plan
from attest.review.status import RunStatus, status_from_rows
from attest.review.support import provider_defer_reason
from attest.review.tier0 import collect_signals, signals_near, unresolved_identifiers

if TYPE_CHECKING:
    from attest.execution.controller import ExecutorAdapter
    from attest.review.executor import ExecutorLimits, ProbeCall

LOCAL_REPOSITORY_ID = "local"


@dataclass(frozen=True)
class SampleCounts:
    """Owner fix 2 (2026-09-03): a response without text is a failed sample,
    not silence; only the model's own empty findings list abstains."""

    samples: int
    intact: int
    no_text: int
    abstained: int
    other: int

    def note(self) -> str:
        return (
            f"samples: {self.samples}; intact: {self.intact}; no text returned: "
            f"{self.no_text}; abstained (empty findings list): {self.abstained}; "
            f"other: {self.other}"
        )


def count_samples(observations: list[object]) -> SampleCounts:
    intact = no_text = abstained = other = 0
    for observation in observations:
        recovery = str(getattr(observation, "recovery", ""))
        if recovery == "no_text":
            no_text += 1
        elif recovery == "empty":
            abstained += 1
        elif recovery in {"intact", "repaired"} or recovery.startswith("salvaged"):
            intact += 1
        else:
            other += 1
    return SampleCounts(len(observations), intact, no_text, abstained, other)


@dataclass
class ReviewRun:
    task_id: str
    alpha: float
    budget: Budget
    results: list[GateResult]
    outcome: GateOutcome
    notes: list[str]
    deferred_reason: str | None
    elapsed_s: float
    diff_digest: str = ""  # SHA-256 of the reviewed diff text; binds receipts to it
    # the local differential stage (fix 5, 2026-09-03): every accepted receipt,
    # and the ones the family policy lets the author see
    certified: list[CertifiedFinding] = field(default_factory=list)
    published: list[CertifiedFinding] = field(default_factory=list)
    verification_reasons: dict[str, str] = field(default_factory=dict)
    # owner item 6: operational status of the run, readable when it is silent
    status: RunStatus | None = None
    evidence: dict[str, FindingEvidence] = field(default_factory=dict)  # item 7


def resolve_full_sha(repo: Path, ref: str) -> str | None:
    """The 40-hex commit id for ``ref``; short ids are normalised here, at the
    entry, so the executor and the certificate validator see one identity."""
    try:
        resolved = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--verify", f"{ref}^{{commit}}"],
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = resolved.stdout.strip()
    return value if resolved.returncode == 0 and len(value) == 40 else None


ABORT_SEAL_REASON = "an earlier review ended before it finalized this journal"


class ReviewSetupError(RuntimeError):
    """Review input could not be prepared before any provider work."""


class ReviewExecutionError(RuntimeError):
    """Review failed after execution began, with accounting state attached."""

    def __init__(
        self,
        *,
        task_id: str,
        phase: str,
        budget: Budget,
        candidate_count: int,
        elapsed_s: float,
    ) -> None:
        super().__init__(f"review execution failed during {phase.replace('_', ' ')}")
        self.task_id = task_id
        self.phase = phase
        self.budget = budget
        self.candidate_count = candidate_count
        self.elapsed_s = elapsed_s


def _empty_outcome() -> GateOutcome:
    return GateOutcome(formal=[], drawer_overflow=[], drawer=[], discarded=[])


def make_task_id(seed: str) -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + hashlib.sha256(seed.encode()).hexdigest()[:8]


def _review_run_entry(
    *,
    task_id: str,
    elapsed_s: float,
    budget: Budget,
    config: ReviewConfig,
    alpha: float,
    files: int,
    phase: str | None = None,
    provider_samples: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    entry: dict[str, object] = {
        "kind": "review_run",
        "task_id": task_id,
        "elapsed_s": round(elapsed_s, 2),
        "spend_usd": round(budget.spent_usd, 6),
        # D-243: the same spend by stage -- discovery, probe, generation --
        # with each stage's calls, tokens, model and cost
        "spend_breakdown": budget.breakdown(),
        "model": config.model,
        "generation_model": config.generation_model,
        "alpha": alpha,
        "files": files,
    }
    if phase is not None:
        entry["phase"] = phase
        entry["outcome"] = "deferred"
    if provider_samples is not None:
        entry["provider_samples"] = provider_samples
    return entry


def _raise_execution_error(
    *,
    cause: OSError | RuntimeError,
    ledger: Ledger,
    task_id: str,
    phase: str,
    elapsed_s: float,
    budget: Budget,
    config: ReviewConfig,
    alpha: float,
    files: int,
    candidate_count: int,
    provider_samples: list[dict[str, object]],
) -> NoReturn:
    reason = f"review execution failed during {phase.replace('_', ' ')}"
    with suppress(OSError, RuntimeError):
        ledger.append(
            {
                "kind": "defer",
                "task_id": task_id,
                "reason": reason,
                "phase": phase,
            }
        )
    with suppress(OSError, RuntimeError):
        ledger.append(
            _review_run_entry(
                task_id=task_id,
                elapsed_s=elapsed_s,
                budget=budget,
                config=config,
                alpha=alpha,
                files=files,
                phase=phase,
                provider_samples=provider_samples,
            )
        )
    raise ReviewExecutionError(
        task_id=task_id,
        phase=phase,
        budget=budget,
        candidate_count=candidate_count,
        elapsed_s=elapsed_s,
    ) from cause


def run_review(
    repo: Path,
    base: str | None,
    config: ReviewConfig,
    provider: Provider,
    *,
    clock: Callable[[], float] = time.monotonic,
    task_id: str | None = None,
    verify: bool = False,
    limits: ExecutorLimits | None = None,
    verification_timeout_s: float = 600.0,
    adapter: ExecutorAdapter | None = None,
    probe_call: ProbeCall | None = None,
    relation_shadow: bool = False,
) -> ReviewRun:
    """One review of ``base``..working tree. With ``verify`` the same
    differential reproduction stage CI runs follows the ranking: the head is
    the committed HEAD, the base is ``base`` resolved to a full commit id, and
    only an accepted receipt reaches the report."""
    started = clock()
    if verify and relation_shadow:
        # Freeze the comparison before discovery, even if a branch moves while
        # the provider is running. The working tree is never a relation input.
        shadow_base = resolve_full_sha(repo, base or "HEAD") or ""
        shadow_head = resolve_full_sha(repo, "HEAD") or ""
    try:
        diff = git_diff(repo, base)
    except (OSError, RuntimeError) as exc:
        raise ReviewSetupError("review setup failed") from exc
    budget = Budget(limit_usd=config.budget_usd, model=config.model)
    diff_digest = hashlib.sha256(diff.text.encode("utf-8")).hexdigest()
    if not config.enabled:
        return ReviewRun(
            task_id=task_id or "",
            alpha=config.alpha,
            budget=budget,
            results=[],
            outcome=_empty_outcome(),
            notes=[DISABLED_REASON],
            deferred_reason=DISABLED_REASON,
            elapsed_s=clock() - started,
            diff_digest=diff_digest,
        )
    if not diff.hunks:
        return ReviewRun(
            task_id=task_id or "",
            alpha=config.alpha,
            budget=budget,
            results=[],
            outcome=_empty_outcome(),
            notes=["no diff to review."],
            deferred_reason=None,
            elapsed_s=clock() - started,
            diff_digest=diff_digest,
        )

    try:
        ledger = Ledger(repo)
        # D-154: a review killed between its last settlement and its journal
        # finalization leaves a torn journal, and the alpha projection below
        # reconciles the journal before a candidate is read -- so without this
        # the repository is unreviewable for good. Sealing appends one signed
        # abort record per torn task; it rewrites nothing.
        # local: attest.review.ci imports this module, so the edge is one-way
        from attest.review.ci import seal_unterminated_delivery_journals

        sealed = seal_unterminated_delivery_journals(ledger, reason=ABORT_SEAL_REASON)
        alpha = ledger.current_alpha(config.alpha) if config.auto_tighten_alpha else config.alpha
        alpha, tighten_note = ledger.maybe_tighten_alpha(alpha, config.auto_tighten_alpha)
    except (OSError, RuntimeError) as exc:
        raise ReviewSetupError("review setup failed") from exc
    # D-161: the per-repository daily ceiling, checked before the first model
    # call. Over it, the review says so in one line and buys nothing.
    if config.daily_budget_usd > 0:
        spent_today, rows_today = daily_spend(ledger.entries(), now=time.time())
        if spent_today >= config.daily_budget_usd:
            reason = (
                f"daily budget ceiling reached: ${spent_today:.4f} of "
                f"${config.daily_budget_usd:.2f} spent in this repository over the last "
                f"24h across {rows_today} review(s); 0 candidates were verified."
            )
            return ReviewRun(
                task_id=task_id or make_task_id(diff.text),
                alpha=alpha,
                budget=budget,
                results=[],
                outcome=_empty_outcome(),
                notes=[reason],
                deferred_reason=reason,
                elapsed_s=clock() - started,
                diff_digest=diff_digest,
            )
    notes = [tighten_note] if tighten_note else []
    if sealed:
        notes.insert(
            0,
            f"sealed {len(sealed)} unfinished delivery journal(s) from an earlier "
            f"review: {', '.join(abort.task_id for abort in sealed)}.",
        )
    task_id = task_id or make_task_id(diff.text)

    feasibility = gate_feasibility(alpha)
    if not feasibility["reachable_with_verification"]:
        elapsed = clock() - started
        ledger.append({"kind": "defer", "task_id": task_id, "reason": "unreachable gate"})
        ledger.append(
            _review_run_entry(
                task_id=task_id,
                elapsed_s=elapsed,
                budget=budget,
                config=config,
                alpha=alpha,
                files=len(diff.files),
                phase="gate_feasibility",
            )
        )
        return ReviewRun(
            task_id=task_id,
            alpha=alpha,
            budget=budget,
            results=[],
            outcome=_empty_outcome(),
            notes=[
                f"gate 1/alpha = {1 / alpha:.0f} exceeds the factory evidence ceiling "
                "even with verification; refusing to run an unreachable gate."
            ],
            deferred_reason="unreachable gate",
            elapsed_s=elapsed,
            diff_digest=diff_digest,
        )
    results: list[GateResult] = []
    outcome = _empty_outcome()
    deferred_reason = None
    certified: list[CertifiedFinding] = []
    published: list[CertifiedFinding] = []
    verification_reasons: dict[str, str] = {}
    evidence: dict[str, FindingEvidence] = {}
    provider_samples: list[dict[str, object]] = []
    phase = "planning"
    try:
        # R-01: stable change units with bounded retrieved context; the plan
        # and every omission are recorded before any sample is bought
        plan = plan_review(repo, diff, base or "HEAD")
        shared_system = ""
        block = None
        if config.context_strategy == "package-cache" and plan.units:
            # owner instruction 4 (comparison only): one cached block for the
            # whole PR -- the package of the first unit's first changed file
            # and its tests -- reused by every sample, generation and repair
            block = package_block_report(repo, plan.units[0].files[0])
            shared_system = block.text
        # D-246: the plan row carries the block's facts, so it is written after
        # the block is built and still before any sample is bought
        ledger.append(plan.to_ledger_row(task_id, package_block=block))
        phase = "proposal"
        # D-111: the share that keeps breadth from starving verification is
        # applied per unit inside propose_plan -- the first unit is bought
        # against the whole budget, every unit after it inside the share.
        proposal = propose_plan(
            plan, config, budget, provider, cache_root=repo, shared_system=shared_system
        )
        ledger.append(
            {
                "kind": "proposal_coverage",
                "task_id": task_id,
                "units_planned": proposal.units_planned,
                "units_read": proposal.units_read,
                "budget_limited": bool(proposal.omitted_units),
                # D-187: `budget-limited` alone leaves the operator to subtract
                # two dollar figures out of a log they cannot see. The clause
                # travels in the row the status is computed from, so the
                # pull-request status can say it too.
                "budget_shortfall": proposal.budget_shortfall,
                # owner instruction 3 of 2026-09-11: which units went unread,
                # so the status line names them instead of counting them
                "units_unread": list(proposal.units_unread),
            }
        )
        if proposal.omitted_units:
            notes.append(
                f"read {proposal.units_read} of {proposal.units_planned} units, "
                "budget-limited; omitted: " + "; ".join(proposal.omitted_units[:3])
            )
        provider_samples = [asdict(sample) for sample in proposal.sample_observations]
        notes.append(count_samples(list(proposal.sample_observations)).note())
        notes.extend(
            "provider sample "
            f"{sample.sample}: stop_reason={sample.stop_reason}; "
            + (
                f"output_tokens={sample.output_tokens}"
                if sample.output_tokens is not None
                else "output_tokens=unknown"
            )
            for sample in proposal.sample_observations
        )
        if proposal.successful_samples == 0:
            # D-179: a provider that rate-limited every call is not a defect in
            # the change and not a defect in the product; it says so, and what
            # to do about it.
            deferred_reason = provider_defer_reason(
                proposal.transport_errors, proposal.sample_errors
            )
            ledger.append({"kind": "defer", "task_id": task_id, "reason": deferred_reason})
        # Observation only — this vetoes nothing and changes no wealth. Every
        # candidate below still reaches the gate exactly as it would without
        # this block; the rows exist so the would-be veto rate can be measured
        # before anyone decides whether it should ever become a gate.
        phase = "identifier_resolution"
        for candidate in proposal.candidates:
            unresolved = unresolved_identifiers(repo, candidate)
            if unresolved:
                ledger.append(
                    {
                        "kind": "identifier_check",
                        "task_id": task_id,
                        "finding_id": candidate.finding_id,
                        "unresolved": unresolved,
                    }
                )
        # F is observation-only: a separate versioned row with no purchase,
        # wealth mutation, ordering effect, or publication path.
        phase = "history_observation"
        for candidate in proposal.candidates:
            history = inspect_history_signal(repo, candidate)
            ledger.append(
                {
                    "kind": "history_signal",
                    "schema_version": HISTORY_SIGNAL_SCHEMA_VERSION,
                    "task_id": task_id,
                    "finding_id": candidate.finding_id,
                    "file": candidate.file,
                    "line": candidate.line,
                    "lookback_commits": HISTORY_LOOKBACK_COMMITS,
                    "triggered": history.triggered,
                    "commit_sha": history.commit_sha,
                    "commit_message": history.commit_message,
                    "priced": False,
                }
            )
        # R-03: classify before any paid reproduction is bought. Facts only
        # (diff, repository, executor host); the class is recorded per
        # candidate and only `regression` may enter V.
        phase = "eligibility"
        executor_reason = executor_unavailable_reason()
        eligibility: dict[str, tuple[str, str]] = {}
        for candidate in proposal.candidates:
            verdict = classify_finding(
                repo, diff, base or "HEAD", candidate, executor_reason=executor_reason
            )
            eligibility[candidate.finding_id] = (verdict.eligibility.value, verdict.reason)
            ledger.append(verdict.to_ledger_row(task_id))
        phase = "static_analysis"
        signals = (
            []
            if deferred_reason is not None
            else collect_signals(repo, diff.files, config.tier0_commands)
        )
        phase = "candidate_evaluation"
        results = (
            []
            if deferred_reason is not None
            else [
                evaluate_finding(finding, alpha, signals_near(signals, finding.file, finding.line))
                for finding in proposal.candidates
            ]
        )
        outcome = apply_gate(results, config.max_findings)
        phase = "candidate_persistence"
        CandidateStore(repo).append(task_id, alpha, results, eligibility)

        n_results = max(1, len(results))
        phase = "review_accounting"
        for result in results:
            ledger.record_review(
                task_id=task_id,
                finding_id=result.finding.finding_id,
                channels_bought=[purchase.channel for purchase in result.purchases],
                spend=budget.spent_usd / n_results,
                wealth_final=result.wealth,
                action=(
                    result.action if result not in outcome.drawer_overflow else "overflow_surface"
                ),
                authority=REVIEW_AUTHORITY_RANKING,
            )
        notes.extend(f"sample error: {error}" for error in proposal.sample_errors)
        if proposal.rejected:
            notes.append(
                f"{len(proposal.rejected)} finding(s) voided (schema/anchor): "
                + "; ".join(proposal.rejected[:3])
            )
        if verify and relation_shadow:
            shadow_deadline = clock() + verification_timeout_s
        if verify and deferred_reason is None and results:
            phase = "verification"
            from attest.review.verification import run_verification_stage

            head_sha = resolve_full_sha(repo, "HEAD")
            base_sha = None if base is None else resolve_full_sha(repo, base)
            if head_sha is None or base_sha is None or base_sha == head_sha:
                notes.append(
                    "verification skipped: differential evidence needs a committed head and "
                    "a distinct base commit (commit the change and pass --base <ref>)"
                )
            else:
                policy_digest = resolve_review_policy(repo, base_sha, config).policy_digest
                stage = run_verification_stage(
                    repo,
                    task_id=task_id,
                    repository_id=LOCAL_REPOSITORY_ID,
                    base_sha=base_sha,
                    head_sha=head_sha,
                    review=ReviewRun(
                        task_id=task_id,
                        alpha=alpha,
                        budget=budget,
                        results=results,
                        outcome=outcome,
                        notes=[],
                        deferred_reason=None,
                        elapsed_s=0.0,
                        diff_digest=diff_digest,
                    ),
                    review_policy_digest=policy_digest,
                    config=config,
                    provider=provider,
                    limits=limits,
                    verification_timeout_s=verification_timeout_s,
                    clock=clock,
                    adapter=adapter,
                    production=False,
                    probe_call=probe_call,
                )
                results = list(stage.results_by_id.values())
                certified = list(stage.certified_by_id.values())
                published = list(stage.published)
                verification_reasons = dict(stage.reasons)
                evidence = dict(stage.evidence)
                notes.extend(
                    f"verification: {finding_id}: {reason}"
                    for finding_id, reason in stage.reasons.items()
                )
                notes.extend(
                    f"suppressed: {item.finding.accepted_receipt.receipt.candidate_id}: "
                    f"{item.reason}"
                    for item in stage.suppressed
                )
        # D-284: spend only the remainder of the verification deadline. The
        # shadow does not require a proposal or feed any publication decision.
        if verify and relation_shadow and deferred_reason is None:
            from attest.review.executor import ExecutorLimits
            from attest.review.relation_shadow import run_relation_shadow

            with suppress(Exception):
                run_relation_shadow(
                    repo,
                    task_id=task_id,
                    base_sha=shadow_base,
                    head_sha=shadow_head,
                    ledger=ledger,
                    limits=limits or ExecutorLimits(),
                    deadline=shadow_deadline,
                    adapter=adapter,
                    clock=clock,
                )
    except BudgetExceeded as exc:
        # D-187: a truncation that really happened says what it cost, and what
        # would have covered it. The constants are unchanged; only the sentence
        # is, and only on the runs where the ceiling actually bit.
        deferred_reason = f"budget: {budget_shortfall_note(exc)}"
        ledger.append({"kind": "defer", "task_id": task_id, "reason": deferred_reason})
    except (OSError, RuntimeError) as exc:
        elapsed = clock() - started
        _raise_execution_error(
            cause=exc,
            ledger=ledger,
            task_id=task_id,
            phase=phase,
            elapsed_s=elapsed,
            budget=budget,
            config=config,
            alpha=alpha,
            files=len(diff.files),
            candidate_count=len(results),
            provider_samples=provider_samples,
        )

    elapsed = clock() - started
    try:
        ledger.append(
            _review_run_entry(
                task_id=task_id,
                elapsed_s=elapsed,
                budget=budget,
                config=config,
                alpha=alpha,
                files=len(diff.files),
                provider_samples=provider_samples,
            )
        )
    except (OSError, RuntimeError) as exc:
        _raise_execution_error(
            cause=exc,
            ledger=ledger,
            task_id=task_id,
            phase="review_run_accounting",
            elapsed_s=elapsed,
            budget=budget,
            config=config,
            alpha=alpha,
            files=len(diff.files),
            candidate_count=len(results),
            provider_samples=provider_samples,
        )
    status: RunStatus | None = None
    with suppress(OSError, RuntimeError, ValueError):
        status = status_from_rows(ledger.entries(), task_id)
    return ReviewRun(
        task_id=task_id,
        alpha=alpha,
        budget=budget,
        results=results,
        outcome=outcome,
        notes=notes,
        deferred_reason=deferred_reason,
        elapsed_s=elapsed,
        diff_digest=diff_digest,
        certified=certified,
        published=published,
        verification_reasons=verification_reasons,
        status=status,
        evidence=evidence,
    )
