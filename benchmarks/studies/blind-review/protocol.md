# Two independent semantic reviews before measuring performance

E-02 / D-303. Measurement support for G-MEASURE-004. No change to an
adjudicator, product, certification, delivery policy, alpha or gate threshold.
Use offline inside the controller. No publishing, assignment of real reviewer
identities, paid calls, external writes or exposure of truth to the product.
This procedure checks submitted ballots. It cannot verify human independence,
completeness of an upstream ground-truth census or actual delivery provenance.

## Freeze before any review

1. Preserve every registered case. First ask two experts, independently and
   blind to product output and assignment group, to examine each entire change.
   This includes controls, out-of-scope changes and changes with no findings.
   Enumerate plausible defect scenarios with affected contract, minimal input,
   observed change, impact, support status, opportunity, evidence and resolution.
   Consolidate the union of both proposals without discarding a unilateral
   proposal. Keep a whole-change review row even for a proposed clean change.
2. A controller with no product involvement freezes the complete opportunity
   roster, original packets and their hashes, and a separate ledger of those
   reviews. Never hand the product the roles, hidden oracles, resolver notes,
   patches from future revisions, truth packets or reviewer order. Preserve
   missing or disputed severity and eligibility. If a scenario is discovered
   later, withhold the measurement pending a new study.
3. Record commitments from two named independent humans and a third human
   resolver. The controller verifies their identity, independence, timestamps,
   source completeness and binding to actual artifacts outside the ballot check.
   Each voter receives separately shuffled opaque IDs. Use a common frozen
   semantic rubric. No voter sees the other's answers or prior outcomes.
4. Use the same procedure on every author-visible message after recording a
   complete actual delivery inventory. Include duplicate publications and all
   channels. Keep purely private signals separate. An abstention remains in
   the original change inventory. Never create a finding ballot for silence.
   The delivery phase must bind to the locked truth inventory and run identity.
   Never pool policies, versions, reruns, thresholds or populations.

## Rubric

A major defect is a demonstrable user-visible failure of a supported behavior
with significant impact, such as loss or corruption of data, a broken core
workflow or a materially incorrect result in normal use. Severity requires
a reachable input, causal evidence and an impact assessment. A test failure,
source location or API difference alone is insufficient. Unsupported execution
or an abstention cannot erase a genuine defect. Record uncertain cases as
unresolved. A critical incident belongs in the major group.

For opportunity ballots use major, other defect, no defect, or unresolved.
A no-defect label requires affirmative examination of scope and intent. For
finding ballots use correct, wrong, redundant, or unresolved. Correct requires
the entire published assertion and causal scenario to be accurate and actionable.
A locator match alone does not count. Duplicate warnings count in the visible
inventory, never as additional detections. Resolve one-to-one semantic links
between accepted claims and opportunities separately, before scoring.

## Agreement and withholding

Compute unweighted Gwet AC1 with the fixed four categories, separately per
phase, before resolution. The [irrCAC reference implementation](https://rdrr.io/cran/irrCAC/src/R/agree.coeff3.raw.r)
describes the chance correction. Report ordinary agreement too. An initial
conflict or either unresolved vote requires an independent third verdict
and written evidence. No resolution may change a concordant, resolved vote.
Record all initial votes. No unilateral omissions, substitution or selective
resolution. AC1 below 0.70 or more than 5% initially disputed requires a new
fully blinded assessment after rubric review. A missing row, incomplete final
verdict or absent evidence makes the corresponding result insufficient.
No scores from empty ballots. The checker never issues a release decision or
calculates product recall or precision. All original gate requirements apply.

## Private directory layout

Only a trusted controller runs the checker. Do not put the roster, key,
reviewer identities or the other ballot in either voter's packet.

- Commit the exact SHA-256 of `roster.json` separately in the study plan.
  It contains `phase` (opportunity or finding), `study`, `rubric`, `truth`,
  `reviewers` and `rows`. Study and rubric are digests of independent
  controller records, including full frozen population and version identity.
  Truth is null during opportunity screening and the digest of final locked
  truth during finding review.
- Reviewers is the ordered list of three distinct controller-verified
  identity digests. Each row has four distinct opaque IDs `case`, `a`,
  `b`, `resolver` and the digest `packet` of the same blinded content.
  No ID may appear twice. Use independent random 32-byte IDs. Digests and
  IDs are 64 lowercase hexadecimal characters.
- Each of `a.json`, `b.json`, `resolver.json` contains `roster` (the
  committed digest), `reviewer` and `votes`. Each vote contains `id`
  assigned to this reviewer, `packet`, `label` and `rationale` (written
  evidence digest). Use `major`, `other_defect`, `no_defect`, `unresolved`
  for opportunities. Use `correct`, `wrong`, `redundant`, `unresolved`
  for actual alerts. The resolver files votes only for disagreements or
  initial uncertainty, including explicit unresolved outcomes.
- Put referenced study, rubric, locked truth, packet and rationale bytes in
  `evidence/<digest>`. The checker requires nonempty ordinary files at most
  32 MiB each, no indirect paths. Retain original ballots and independent
  verification records separately. Hashes provide consistency only.
- Run `python scripts/corpus/blind_ballots.py <private-root> --roster <digest>`.
  Reject any malformed or missing record. `complete` means internal ballot
  completeness and agreement only. Human verification, delivery validation,
  case completeness upstream of the roster, semantic claim matching and gate
  assessment remain outstanding even when the checker succeeds.
