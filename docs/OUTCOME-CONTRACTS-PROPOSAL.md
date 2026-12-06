# Native Outcome Contracts

**Status:** reviewed design; deterministic runtime, protected profile obligations,
system-impact selection, exact native pytest-case receipt adapter and generated TruDag
staging implemented. Production controller isolation/authority, richer capability adapters,
reviewed graph replacement/retirement and adopter enrollment remain outstanding. See
README for supported commands and explicit limitations.

**Design baseline:** delivery-assurance-tool `0df6c323e` (criteria, declared checks and
recorded decisions). Target Python 3.11+, existing pinned TruDag/TSF integration.

## 1. Purpose and boundaries

Delivery assurance should make a significant operation's **observable business result** a
requirement of delivery, not just a successful execution. For example, a command can return
202, its job can succeed, and a UI can show a populated result while publishing the wrong
entity, destroying an approved selection, or assigning an output to another operation.
All three technical success signals can be true while the operation's contract is false.

A project declares one owner-local Outcome Contract for an operation. An Outcome Contract is
a stable collection of observable clauses, each linked to existing goal criteria and native
executable evidence. A project's domain owners decide what is correct; delivery-assurance
decides whether the evidence required for that declaration is complete, authoritative and
passing for this candidate and decision.

The assurance claim is bounded by declared effects, scenarios, observation horizons
and reviewed native oracles. A passing contract cannot prove that the requirements
themselves are complete or correct. Admission, evidence quality, and a post-green
semantic escape loop (§11.1) address that distinct risk.

The intended flow is:

1. **Before implementation:** discover significant operations, settle the intended outcome,
   identify invariants, partial outcomes, preservation and recovery, and agree on how those
   claims can be disproved. Admit the verification plan.
2. **Merge:** prove the required clauses with deterministic, focused native checks and
   qualified negative controls. Admit changes to the contract and proof implementation.
3. **Pre-release:** prove applicable clauses through actual integrated observation boundaries
   on an immutable integrated candidate; run required representative variants and recovery
   journeys. Keep expensive checks off the fast development path.
4. **Completion:** account for every applicable clause and required decision, distinguishing
   demonstrated contradiction from insufficient evidence and from demonstrated pass.

This is a general-purpose feature, not a verifier specific to one platform. Web, worker,
CLI, library, infrastructure and data-pipeline operations use the same model. A synchronous
operation need not invent a job. A library need not invent a UI. Profiles can define
additional project-specific obligations or decisions. No route/framework is privileged.

**Non-goals:** a test DSL, assertion generation, test scheduler, model-quality engine,
domain ontology, test execution sandbox, replacement for TSF, generalized requirement
manager, or claim that a syntactically valid contract makes an assertion adequate. The
existing trust boundary remains essential. The tool supports project policies; it does
not autonomously decide what products should do.

## 2. Build on the existing implementation

| Existing owner | What it already does | Extension |
| --- | --- | --- |
| `delivery_assurance/traceability/criterion/criterion_service.py`: `scan`, `evaluate`, `Criterion`, `Link`, `Check` | Find stable goal IDs, test markers and declared checks; report unknown/unlinked criteria; distinguish pending and decided requirements; maintain criterion lock. | Reuse the same report/index to resolve criteria and evidence references. Do not parse goals or test annotations again. |
| `criterion_fingerprint`, `emit_tsf`, `serialize_generation_policy` | Hash criterion and linked test files/declarations; emit normative `CRIT-*` claims and `CRITEVAL-*` leaves; update one decision's generated entries. | Extract a shared generation/policy reconciliation primitive; outcome compiler emits only outcome-specific leaves and links to existing claims. Preserve hand-written claims and all unrelated required evaluations. |
| `record_check`, `check_result` | Record declaration, candidate, exit code and log fingerprint; check freshness. | Keep existing API and evidence format for existing criteria. A coarse whole-check exit code alone is not sufficient outcome evidence; a typed outcome receipt references this check and identifies specific observations. |
| `delivery_assurance/gating/system/system_service.py`: `load_plan`, `affected`, `changed_paths` | Strict v1 system plan, independent graph roots, path impact plus transitive consumers, fail-safe all selection for global/unmapped paths or empty diff. | Reuse these primitives for contract selection and graph partition; associate operation ownership with a plan system, not a second dependency graph. |
| `delivery_assurance/gating/policy/policy_domain.py` and `delivery_assurance/gating/gate/gate_service.py`: `required_evaluations`, `verify_gate`, `check_evaluation` | Explicit decision evaluation IDs and definition fingerprints; lint and score; require direct score and exactly one matching observed completion result, candidate and environment. | Reuse unchanged v1 policy and validator-result envelope. Native outcome leaf validator verifies typed proof receipts before appending completion result. |
| Existing graph and validator code | Protected assurance workspace, trusted validation and score output. | Ship reusable outcome validation function and TSF adapter registration example; keep project's other validators. |

Keep policy version 1 and graph format intact. The outcome feature is additive and opt-in.
There is no second pass/fail definition: 0 is all required evaluations passed, 1 is a
verified contradiction, 2 is incomplete (including invalid/stale/skipped/missing).
Just as today, strict graph/tool failure blocks interpretation; after usable evidence has
been read, a contradiction takes precedence over incompleteness while both are reported.

## 3. Ownership and catalog

A project opts in with a **protected** outcome catalog naming an enrollment profile,
owner-local contract files and a proof registry (or several owner-local registries).
Files can be maintained alongside the code they govern; admission and verification
resolve them from an approved snapshot, not blindly from the candidate's working tree.

Prefer **YAML for human-authored catalogs, contracts, profiles and proof registries**:
reviewers should read and edit concise, commented declarations; use strict JSON for
machine receipts, locks, generated artifacts and policy interchange. Accept JSON as a
fully equivalent authoring format. The reason for the original JSON-only proposal was
dependency cost and strict parsing, not a semantic constraint.

There is already YAML-like support in `delivery_assurance_criteria.parse_manifest`,
but it is not a general or strict YAML loader: it recognizes a top-level mapping and
one flat `checks:` list, splits inline lists on commas, strips comments without
quote awareness and overwrites duplicate mapping keys. The existing
`delivery_assurance.parse_json` rejects duplicate keys and non-finite numbers.
Reuse strict JSON parsing; do not expand the flat parser into a second YAML
implementation or silently change legacy evidence-manifest semantics. A full,
maintained YAML parser plus strict schema/loader configuration is a **new dependency
decision** requiring approval (not currently declared in `pyproject.toml`). If that
approval is unavailable, ship JSON authoring/interchange first; never advertise
general YAML while using the legacy subset parser.

Both authoring formats load into one versioned, JSON-compatible typed data model.
Require a single document, string mapping keys, exact scalar types, strict duplicate
key rejection and explicit null/boolean semantics; reject ambiguous implicit YAML
types (e.g. dates and legacy boolean spellings), aliases/anchors, merge keys, custom
tags, nonfinite numbers and unknown fields. Bound document size and nesting. Numeric
domain thresholds belong in the native oracle definition rather than relying on
floating-point formatting in the contract. Validate the same schema and semantic
references after either load. Publish JSON Schema for YAML/JSON editor support;
schema validation alone is not admission.

One canonical encoder produces sorted-key UTF-8 JSON from the validated model;
preserve ordered arrays, sort only fields declared unordered sets by their stable key,
reject duplicate members, and encode integers deterministically. Version the encoder
and domain-separate hashes by document type, schema version and canonicalization
version. Comments, whitespace, map ordering and source format do not change semantic
digests; a change to normative prose, scenario/effect bindings, or proof requirements
does. Keep raw source hashes separately for provenance. Test equivalent YAML/JSON
fixtures for identical normalized model, fingerprints and compiled policy.

Illustrative YAML catalog (paths relative to catalog directory):

```yaml
version: 1
profile: integrated-product-v1
system_plan: system-plan.json
operations:
  checkout.fulfill:
    system: checkout
    contract: checkout/outcomes/fulfill.yaml
    anchors: [src/checkout/fulfill.py]
proof_registries: [checkout/proofs.yaml, shared/proofs.json]
exclusions: []
```

The catalog is the explicit inventory of enrolled significant operations and the scope of
the tool's coverage claim. It is not a substitute for discovering operations: the project
or its workflow supplies inventories of relevant commands/routes/jobs/provider gateways,
UI-only transitions, CLI operations or other appropriate anchors. Discovery adapters may
propose inventory changes from framework registrations. Static admission compares that
authoritative inventory against the catalog, rejecting a significant affected operation
without an active contract or approved exclusion. The CLI must never claim coverage of
unknown operations from heuristics alone. In strict enrollment, missing/malformed
inventory blocks admission; in early advisory enrollment, unknown coverage is reported
as advisory, never as complete outcome assurance.

Exclusions name operation, owner, justification, approval reference, scope and (if
temporary) expiry. No implicit exclusion from a missing file or a changed operation ID.
Excluded operations and their approval history appear in the audit artifact. Protect and
review changes to inventory, profile, exclusions, contracts, proof selectors, and
generation inputs against the approved baseline. Deleting a declaration cannot silently
remove a required evaluation.

An operation's owning system is its sole graph owner even when the outcome spans systems;
a proof can be shared by many contracts. If a project has one graph, omit the optional
system plan and designate a single graph owner. Multiple graphs use the existing
system-plan ownership and consumer edges. Validate proof dependencies against the plan;
if a producer can affect an operation owned by a consumer, the corresponding owner must
be reached by the existing consumer closure (or be selected globally). An undeclared
dependency is admission incomplete, not a reason for a new competing impact engine.

## 4. Version 1 contract format

Example excerpt: a generic order fulfillment action must publish the correct asset
while retaining previously approved state. This illustrates the declaration shape;
a strict profile still needs any other applicable scenario/effect obligations
(e.g. duplicate submission, authorization failure, concurrent changes).

```yaml
version: 1
operation: checkout.fulfill
owner: checkout
entrypoint: Confirm fulfillment for an order
significance: [customer-visible, durable]
boundaries:
  admission: POST /orders/{id}/fulfillment
  execution: fulfillment worker
  persistence: order and fulfillment records
  read: GET /orders/{id}
  presentation: order detail screen after refresh
effects:
  fulfillment: newly created items and their ownership
  status: caller-visible completion or partial status
  selection: previously approved selection and unrelated orders
scenarios:
  successful-fulfillment:
    context: Eligible order with an approved previous selection
    effects: [fulfillment, status, selection]
  partial-and-retry:
    context: One item becomes unavailable; regain availability and retry
    effects: [fulfillment, status, selection]
clauses:
  - id: deliver
    kind: outcome
    scenario: successful-fulfillment
    effects: [fulfillment, status]
    expect: The caller sees the correct complete fulfillment for this order.
    criteria: [fulfillment.SC1]
    proofs:
      merge: [{proof: fulfill-db, assertion: correct-result}]
      pre-release: [{proof: fulfill-browser, assertion: correct-result}]
    negative: [{proof: fulfill-db-wrong, assertion: correct-result, against: fulfill-db}]
  - id: identity
    kind: identity
    scenario: successful-fulfillment
    effects: [fulfillment]
    expect: Admission, execution, persistence, read and screen refer to the same order and fulfillment.
    criteria: [fulfillment.SC1]
    proofs:
      merge: [{proof: fulfill-db, assertion: same-identity}]
      pre-release: [{proof: fulfill-browser, assertion: same-identity}]
    negative: [{proof: fulfill-db-wrong, assertion: same-identity, against: fulfill-db}]
  - id: partial
    kind: partial
    scenario: partial-and-retry
    effects: [fulfillment, status]
    expect: A partial result is visible as partial; completed items stay available; retry completes only missing items.
    criteria: [fulfillment.SC2]
    proofs:
      merge: [{proof: fulfill-db-partial, assertion: partial-and-retry}]
      pre-release: [{proof: fulfill-browser-partial, assertion: partial-and-retry}]
    negative: [{proof: fulfill-db-bad-partial, assertion: partial-and-retry, against: fulfill-db-partial}]
  - id: preserve
    kind: preservation
    scenario: successful-fulfillment
    effects: [selection]
    expect: The approved previous selection and unrelated orders remain unchanged.
    criteria: [fulfillment.SC3]
    proofs:
      merge: [{proof: fulfill-db, assertion: unchanged}]
      pre-release: [{proof: fulfill-browser, assertion: unchanged}]
    negative: [{proof: fulfill-db-overwrite, assertion: unchanged, against: fulfill-db}]
  - id: preserve-on-retry
    kind: preservation
    scenario: partial-and-retry
    effects: [selection]
    expect: Partial completion and subsequent retry preserve the selection and unrelated orders.
    criteria: [fulfillment.SC3]
    proofs:
      merge: [{proof: fulfill-db-partial, assertion: unchanged}]
      pre-release: [{proof: fulfill-browser-partial, assertion: unchanged}]
    negative: [{proof: fulfill-db-partial-overwrite, assertion: unchanged, against: fulfill-db-partial}]
```

- `operation` is stable, globally unique within the assurance root; `owner` must
  match the catalog's registered owner. An operation can be renamed only via reviewed
  replacement/retirement. A clause ID is unique within its operation; full stable key is
  `(operation, clause)`. These are not test names or display labels.
- `entrypoint`, `expect`, effect, scenario-context and boundary descriptions are
  normative human-readable text; the tool does not evaluate them. `kind` supports
  outcome, invariant, preservation, partial, failure, recovery and identity; the
  profile may require specific kinds. Multiple clauses of a kind are allowed;
  project-specific classifications can be supplementary metadata. All applicable
  clauses are mandatory; no weights or averaging.
- Each clause has a single stable `scenario` ID and nonempty `effects` references
  within that scenario's declared effect set. Give independent promises separate
  clause IDs. Bind every required phase to that scenario's exact positive cases
  and approved evidence capabilities. A positive proof can have multiple case
  observations, each with its own scoped identity; negative control scenarios
  name a distinct perturbation of their paired positive proof.
- The profile requires an outcome and explicit treatment of applicable invariant/identity,
  preservation, partial/failure, recovery, external effects and relevant temporal/concurrent
  behavior. If a kind, scenario or boundary genuinely does not apply, use an explicit
  `not_applicable` entry with a reason and owner approval reference.
  Record a `dispositions` list keyed by a stable profile obligation ID and optional
  scenario/effect scope, with status (`not_applicable` or `unresolved`), reason and
  owner approval reference for N/A. A material obligation with unresolved status
  remains blocking; it is not satisfied by an approval. Intentional coverage
  exclusions use the existing catalog exclusion mechanism and remain outside the
  claimed scope. For example a pure calculation cannot yield durable partial state;
  its malformed inputs still need negative evidence. Missing entries are not N/A.
- The boundaries map records the actual observation points. Keys above are a profile
  convention, not universal implementation components. For an integrated product profile,
  admission, execution (when asynchronous), persistence, read and UI (when applicable)
  are required. Other profiles name API, filesystem, library or infrastructure observations.
- Each clause references one or more **active** criterion IDs from the existing scanner.
  A pending or decided criterion cannot stand in for executable proof. During planning a
  referenced criterion may be proposed but unimplemented; strict gates require it active
  and correctly linked. The clause elaborates verification-specific detail not already
  expressed by the criterion; do not copy an entire goal into the contract.
- Each decision's `proofs` list is a nonempty **all-of** set of exact proof and assertion
  references. A missing required phase is incomplete. Distinct representative variants
  are distinct bindings, not ambiguous alternatives selected after seeing results.
  Conditional applicability is resolved into an approved concrete binding set at planning,
  not evaluated against runtime outcomes. Additional decision names are supported through
  the profile. A contract need not invent a second test for the same assertion.
- Each `negative` binding designates one deliberate counterexample of the same
  observed assertion and its paired positive proof. A profile can require multiple
  counterexamples and phase-specific qualification. See §7 for default requirements.
- Contract fields are strictly typed, reject unknown keys, duplicate keys/IDs, unsafe
  paths, unsupported versions and empty required values. Canonical ordering does not
  affect semantic fingerprints. A contract lock records approved clause meaning and
  proof bindings, with tombstones for retirements. Approval proceeds through the
  existing protected review process; a command updating a lock does not confer approval.

### 4.1 Semantic coverage is an admission obligation, not just a runner result

A clause's free-form expectation can describe any operation, but arbitrary prose is not
evidence of adequate semantics. A contract with one happy-path clause saying "the
result is correct" and an assertion that checks a count can achieve perfect traceability
and still ship the wrong product. The first risk is an omitted effect or scenario; the
second is a weak or wrong oracle for an effect that was named.

For each significant operation, the owner inventories **effects** (outputs, mutations,
messages, external obligations, user-visible or durable state and things that must
remain unchanged) and **scenarios** (initial state, inputs/actors, triggering event or
sequence, permitted alternatives and material failure or race conditions). Give these
stable IDs. A scenario identifies the effects relevant to it, including forbidden
changes/absence of an effect; a clause names its scenario, affected effects and precise
normative expectation, including its temporal boundary where relevant. Separate
assertions/clauses if one can pass while another independent required effect fails.
Contract semantics remain human-readable references to existing goals and native
verification definitions; don't invent an executable predicate or temporal DSL.

Admission forms a coverage table of declared relevant scenario/effect pairs, criteria,
clauses, proof bindings and decisions. Reject unknown or unaddressed pairs, and
proofs whose positive scenario or boundaries do not match the clause. A single
native journey can observe several effects or scenarios, but the adapter reports
separate concrete case/observation identities (distinct proof identities for distinct
scenarios; the underlying run/artifacts may be shared); their bindings are all-of.
Legitimate alternative outcomes need an approved native oracle that distinguishes
their conditions and verifies the applicable branch, and required positive scenarios
must exercise each material branch. Do not let a runtime outcome select which
obligation is checked (e.g. a job declares itself partial to avoid the success check).
The table covers **approved relevant** pairs, not a universal Cartesian product; an
owner explicitly excludes irrelevant cases or records a risk, with the profile
determining mandatory scenario classes. Cases of unknown relevance or unknown
semantics are not N/A.

Profiles guide discovery rather than prescribe domain-specific schemas: prompt for
input/identity, correct value and cardinality of all outputs, authorized and forbidden
side effects, pre/post state, preservation, rejection, partial/failure and retry,
duplicate/concurrent operations, external and delayed effects. For each material
class, require a concrete scenario/binding, an approved genuine N/A, or an unresolved
coverage finding. Use domain and risk to choose representative members (including
boundary/adversarial cases) instead of assuming a finite set exhausts the input space.
Changes to a criterion, scenario/effect inventory, boundary, oracle/rubric, or declared
coverage invalidate the associated approval and evidence fingerprint.

The report separates:
- **Semantic coverage:** scoped owner-approved inventory, scenario/effect/criteria
  traceability, unresolved obligations, exclusions and test limits. No tool can
  prove the inventory exhaustive from its own declarations; reviewers must compare it
  with actual operation boundaries, goals, user journeys and incident history.
- **Evidence quality and execution:** verified observations under exact admitted
  definitions/scopes, qualified controls, sampling and environment limits.
- **Delivery decision:** all mandatory coverage and evidence are demonstrated for the
  declared scope. A material unresolved semantic question, unsupported required
  capability or uncovered effect/branch makes it incomplete (2), even with passing
  leaves. Independently verified counterevidence is contradiction (1). Show both
  when present. Advisory findings and explicitly excluded risks remain visible but
  are not claimed as verified scope. Zero is a bounded assurance decision, never
  proof that all real-world intentions or future executions are correct.

### 4.2 Expressiveness across domains: challenge the model, don't add an assertion DSL

Probe the contract/adapter seam before committing to v1. The following are adversarial
acceptance examples, not a taxonomy of mandatory clause types. Each must be expressible
as concrete effect/scenario obligations with native executable or review evidence.

| Operation and false green | Required semantics and evidence shape |
| --- | --- |
| Pure library calculation returns the right shape but wrong rounding or units. | Reference examples, independent oracle or property/metamorphic checks across boundary inputs; compare values, not type/shape alone. |
| Asset generation returns all files but the subject or requested style is wrong. | Separate count, attribution and fuzzy quality obligations; approved rubric and dataset/sampling rule, representative unacceptable outputs and native quality evaluator or reviewer. |
| Import reports 100 records processed but drops one and duplicates another; retries overwrite previously accepted rows. | Exact membership/multiplicity, identity and lineage, record-level errors and aggregate reconciliation; pre/post preservation and retry case with partially committed state. |
| Two asynchronous orders succeed but share one result; a duplicate request bills twice or a late completion overwrites newer state. | Native interleaving/retry scenarios with distinct correlation IDs, allowed state histories, time bounds, final ownership, deduplication and forbidden extra effects; exact observation of every participating identity. |
| Deployment command exits successfully but a canary receives stale configuration; rollback silently loses a setting. | Inspect the actual target and versioned configuration, post-deploy read/health checks, bounded convergence and rollback preservation; do not equate a dry run with deployed acceptance. |
| Payment is marked sent after a mocked provider success although settlement never occurs or an extra charge appears. | Separate submitted, accepted, settled and reconciled effects; provider-authoritative observation or controlled-equivalent scope and ledger reconciliation; scope/freshness/state distinct from local success. |
| A human approves a report with missing required evidence, or an assessment is inconclusive. | Approved review rubric, frozen subject/evidence, qualified reviewer identity and recorded rationale; explicit accept/reject/abstain under a predetermined decision rule, not a bare approval flag. |

The generic model guarantees named obligations, exact coverage and authoritative
receipt checking. Domain logic stays in native assertions, property tests, statistical
quality suites, history checkers, provider reconciliation and approved review adapters.
A probabilistic evaluator defines its score, threshold, sample population/size, seed or
sampling protocol, uncertainty/tie policy and acceptance rule in a reviewed, versioned
native definition. No averaging across mandatory clauses and no silently treating an
unavailable signal or low-confidence adjudication as acceptance. Technical deterministic
merge checks may support a fuzzy clause but cannot replace its actual quality acceptance
in a required later phase. Keep single-run, aggregate/sample and human-reviewed evidence
semantics distinct; qualify adapter capabilities explicitly. Thresholds, case populations
and review rules cannot change after results are seen.

For eventual/continuous effects, name the observation horizon, deadline and required
checkpoints in the scenario/oracle. A timeout in the runner is incomplete; a sufficiently
observed missed domain deadline is a contradiction. A pass over a finite history is not
a guarantee of indefinite safety. Where an external effect or human decision is not yet
authoritatively observable, earlier phases may demonstrate narrower obligations only;
completion waits for the required phase or advertises the explicitly narrower scope.
Unsupported receipt capabilities or inability to distinguish scenario membership, time,
multiplicity, sampled populations or the review decision must block the required
decision, not be papered over with a free-text adapter field.

### 4.3 Extensibility boundary

Keep the core schema small: stable operation/effect/scenario/obligation identity,
normative text/criterion reference, phase/capability and exact proof bindings, scoped
observations and dispositions. New project-specific meaning is expressed in versioned
native definitions and protected profiles/adapters; the tool verifies required
capabilities by identifier/version, manifests and typed receipt fields, not by
interpreting arbitrary text. Unsupported required fields/capabilities fail closed.
For example, a human quality acceptance clause may bind a proof with
`requires: [adjudicated-review-v1]` in a required acceptance phase. The native
definition fixes the rubric, review set, authorized reviewer/quorum and aggregation
rule. The adapter's versioned receipt payload identifies that exact reviewed set,
each decision or abstention, reviewer authority and rubric digest; it verifies that
the rule was applied, rather than converting an arbitrary review comment into green.
A sampled-quality proof analogously binds a versioned evaluator and verified sample
manifest and disposition. The capabilities are registered/validated by trusted
adapters, not chosen or implemented by the candidate contract.
A new scenario class or adapter need not change the core schema. If a domain cannot
adequately express its observation or decision using the admitted model, record an
unresolved capability and extend/version that boundary with a fixture reproducing
the gap before claiming enforcement. Do not introduce catch-all semantic metadata
that old validators ignore while claiming coverage.

## 5. Native proof selectors, not a test language

A proof registry entry names an existing executable verification unit, with stable
selector and scenario identity. Its commands live in normal tests, the existing
`assurance/evidence.yaml` declared check, or the trusted runner configuration. Outcome
manifests do not contain shell commands, arbitrary expressions, mutation code, URLs to
execute or business assertions. A proof may be declared once and referenced from many
clauses or owner graphs.

Example entry (registry is a v1 object containing a `proofs` map):

```json
{
  "fulfill-db": {
    "adapter": "pytest-observations-v1",
    "selector": "tests/test_fulfillment.py::test_confirm_fulfillment",
    "scenario": "successful-fulfillment",
    "mode": "positive",
    "decision": "merge",
    "criteria": ["fulfillment.SC1", "fulfillment.SC3"],
    "assertions": ["correct-result", "same-identity", "unchanged"],
    "observes": ["admission", "execution", "persistence", "read"],
    "dependencies": ["checkout", "warehouse"],
    "definition_files": ["tests/test_fulfillment.py", "tests/conftest.py"],
    "fixtures": ["fulfillment-fixture-v1"],
    "resource_profile": "postgres"
  },
  "fulfill-db-wrong": {
    "adapter": "pytest-observations-v1",
    "selector": "tests/test_fulfillment.py::test_confirm_fulfillment[wrong-result]",
    "scenario": "succeeded-with-wrong-fulfillment",
    "mode": "negative-control",
    "decision": "merge",
    "criteria": ["fulfillment.SC1"],
    "assertions": ["correct-result", "same-identity"],
    "observes": ["admission", "execution", "persistence", "read"],
    "dependencies": ["checkout", "warehouse"],
    "definition_files": ["tests/test_fulfillment.py", "tests/conftest.py"],
    "fixtures": ["fulfillment-fixture-v1", "wrong-fulfillment-v1"],
    "control": {
      "against": "fulfill-db",
      "perturbation": "Wrong order result while command and execution report success"
    },
    "resource_profile": "postgres"
  }
}
```

Fields are declarations that the adapter verifies, not self-asserting proof.
`adapter` is a protected, versioned adapter identity. A proof's optional
`requires` list names versioned evidence capability IDs; the profile declares
mandatory capabilities for its admitted obligations and validates the combination.
The protected describe/attest APIs must implement and verify them, including their
typed receipt fields. For example a required `attested-external-state-v1` capability
cannot be implemented by merely labeling a local mock that way. Unknown required
capabilities are incomplete. Selectors identify exact native tests or named declared
checks. Parameterized cases resolve to exact case IDs; broad
selectors require a trusted enumeration with precise expected members and no empty
selection. Criteria links must resolve to existing scanner markers or declared
`Check.proves` mappings, not just repeated IDs in the registry. For a framework without
marker scanning, a declared check can provide the link; the adapter must still prove the
specific scenario. Validate assertion IDs and boundary IDs against their declarations.
Proof definitions include relevant test helpers, fixture and adapter inputs; protected
runner recipes supply their full input manifests and environment identities.
`resource_profile` is a scheduling hint resolved by the project's controller, not
a new scheduler or authority to allocate resources.

Two adapter capabilities are sufficient for the initial deterministic pilot; neither
by itself covers all of §4.2:

- **Exact native-test results:** collect identity and completed result of a named test
  or parameterized case using native output/reporting. If the entire named test is one
  assertion boundary, the test identity itself can be the assertion ID.
- **Named observations:** ordinary tests use framework-native assertions and, where
  necessary, thin reporting hooks to identify assertion/checkpoint results and observed
  facts. This supports multiple clause bindings from one test journey without requiring
  reruns or duplicating assertions. A check adapter may wrap a declared check and verify
  its structured observations and underlying log hashes.

A test framework plugin, browser harness, custom simulator or externally adjudicated
review protocol can implement the same receipt boundary, but an exact-test adapter
cannot automatically attest a sampled quality result, external state or human decision.
Those require separately qualified capabilities with the authoritative source,
decision rule and native report facts described in §4.2. Projects may add adapters
without changing the contract schema. The generic engine checks identity, capability,
required observations and result; the adapter verifies framework-specific meaning.
A nonzero process exit alone is not an observation failure, and an exit zero is not
proof that the exact test ran. A coarse suite-wide JUnit record cannot prove distinct
assertion IDs unless the adapter can attest them. A project can use one exact test per
clause instead of adding an observation hook. Do not define a universal assertion API.

## 6. Decisions and pre-implementation admission

A protected profile defines required decision phases, applicable clause kinds,
boundary requirements, allowed adapters and their evidence capabilities, freshness
requirements and selection scope. Ship a generic deterministic merge + integrated
pre-release profile as the initial example; projects can define other profiles
(e.g. deployment canary, library integration, hardware validation). A profile may add
strength but cannot reinterpret missing evidence as pass.

Separate two static decisions to accommodate planning before test implementations exist:

| Decision | Required work | What a 0 means |
| --- | --- | --- |
| Planning admission | Approved inventory/contract, active or explicitly proposed criteria, exact intended selectors/check IDs, scenario/negative case and boundary plan, owner decisions, no unexplained omissions. Missing test implementations are an explicit list. | The operation has an admitted verification plan, **not** that evidence exists. |
| Merge admission | Re-resolve against candidate and approved contract/lock, actual active criteria and selected native test/check identities, complete phase assignments, compatible adapters, proof input manifest and graph/policy compilation. | The inputs form a complete executable assurance plan, **not** that tests passed. |
| Merge verification | Focused, normally deterministic evidence for every clause assigned here; qualified controls. | Exact merge candidate satisfies merge requirements. |
| Pre-release verification | Integrated candidate evidence for every clause assigned here; full required observation paths, variants and applicable recovery, plus qualified controls per policy. | Exact integrated candidate satisfies release requirements in that verification environment. |
| Completion | All required phase decisions for the same admitted integrated candidate are checked, and any separately required deployed acceptance is checked against its actual environment. | The requested end-to-end delivery decision is demonstrated; no required clause or phase is missing. |

For the integrated-product profile all applicable clauses require both merge and
pre-release bindings by default, even where the latter share one journey. Merge checks
may use deterministic provider fixtures and focused integration boundaries; release
must demonstrate an actual product journey and identities across all applicable
boundaries. A controlled provider substitute is allowed, but replacing the persistence,
projection or UI path that the claim requires is not. Provider-schema compatibility
and semantic result quality remain separate goals/clauses, whose fixtures and thresholds
are owned by the project. Real quality, external side effects and human-reviewed
acceptance may need a later named phase; the profile cannot defer a material
obligation indefinitely or count deterministic fixture evidence as its fulfillment.
Where a substantive claim is not yet observable, explicitly separate the relevant
earlier deterministic subclaims, required later acceptance clause and phase bindings;
a narrowly scoped merge decision must not imply the later clause passed. Do not
weaken the later acceptance rule simply to run it deterministically at merge.

Reviewers confirm the scenario/effect coverage table and intended semantics at planning,
check oracle implementation and fixture/negative adequacy before merge, and review
proposed changes or exemptions. The owner nominates material omitted/wrong-effect
examples independently of the implementation test, and reviews the actual expected
domain facts or rubric before accepting the proof. For high-risk effects the profile
requires a reviewer or oracle independent of the implementation author; shared mistakes
between the product and oracle are not caught by a passing test. Reuse existing goal
review and PR approvals with bound digests: do not create additional signoffs for
every clause or every run when approved semantics and definitions are unchanged. The trusted controller
enforces that approved inputs, not arbitrary changes from candidate execution, define
the decision. Planning selectors may be declared before they exist. Merge admission
must enumerate and resolve actual selectors; a missing selector is not deferred to
a silently skipped test.

## 7. Negative controls: prove the check can detect the wrong result

A danger of traceability-only assertions is that the test merely checks that a job
completed. A qualified negative control demonstrates that the same substantive check
rejects a deliberate domain counterexample. It is a planned evidence obligation,
not a generic mutation-testing engine.

Default rules:

1. Require at least one admitted negative binding for every applicable clause. Qualify
   each substantive assertion at its first required verification phase (normally merge);
   a later-only native rubric/authority may need later-phase qualification. The positive
   and negative selector pair use the **same assertion boundary**
   and definition fingerprint (the selected inputs may differ). A scenario-specific
   failure/recovery check can use a contrasting invalid recovery or corrupt preservation
   fixture. Shared controls can qualify many clauses only when each targeted assertion
   actually executes and rejects the counterexample. For a complex journey, run each
   targeted assertion independently (or collect all assertions) so an earlier failure
   does not impersonate later observation.
2. At least one primary outcome negative must explicitly preserve superficial technical
   success where applicable — e.g. accepted command, succeeded job, valid schema or
   rendered result — while changing the business value or identity. The trusted adapter
   verifies those preceding success observations and confirms the substantive assertion
   rejected the wrong value. For an operation without a job, use its relevant technical
   success signals. Declaration and fixture review establish what constitutes a domain
   counterexample; a generic engine cannot infer it.
3. A qualifying control executes in a dedicated test context using a reviewed fixture,
   controlled provider response or equivalent seam. Observe through the same production
   boundary as the positive proof. The perturbation changes the intended result, not the
   expected assertion or gate. Never modify production state or weaken assertions to
   manufacture a negative. A purposely failing independent test that has nothing to do
   with the positive proof doesn't qualify.
4. Require the exact targeted assertion or native acceptance rule to produce a
   **verified rejection** on the control. Wrong assertion, initialization crash, timeout, zero test collection, skip, expected
   failure/xpass metadata without underlying observation, or failed setup is incomplete.
   If the targeted assertion actually runs and accepts the counterexample, the
   negative qualification itself is a verified contradiction.
5. Bind paired receipts to the same candidate, common assertion implementation, runner,
   definition and environment. A control is rerun when any of those or its perturbation
   changes. Profile policy may qualify an identical input set once at merge and carry
   its qualification to a release decision via a separately verified phase receipt;
   never pretend the control ran in the release environment. A profile may require
   distinct negative controls in release where the integrated assertion is new or differs.
   The default requires qualification of each distinct substantive assertion implementation
   used in any required phase; sharing a human-readable assertion ID does not make two
   implementations identical.

Controls demonstrate discrimination against particular known mistakes, not universal
oracle adequacy. Review material counterexample classes: omitted output, swapped
identity, duplicate effect, incorrect value, forbidden side effect, stale result,
late/partial state and misclassification (including wrong-but-plausible quality).
A high-risk or fuzzy assertion warrants multiple independent counterexamples and
representative valid-but-different examples; record the review of these classes in
the same planning/PR approval. For statistical or human adjudication, qualify the
same rubric/decision procedure on approved acceptable and unacceptable reference
subjects with the expected disposition; blind/holdout examples where appropriate.
Do not require a deliberately failed test process when the native protocol yields a
verified reject disposition instead. Unreviewed aggregates, a single obvious bad
example and the implementation's own result used as its expected answer do not
establish oracle independence. If a profile cannot qualify a necessary control,
remain incomplete, not automatically exempt.

The receipt stores raw status (negative expected assertion failure or reject disposition)
separately from interpreted qualification (pass). A real business result that is legitimately partial may pass
its positive partial-result assertion, but the same result wrongly exposed as complete
must fail its negative case. No negation of an unknown outcome.

## 8. Receipt and trust model

Normal runners produce reports; a **trusted adapter** in the verification/control plane
verifies the actual execution, binds observed identity to the report, and produces a
typed immutable receipt. The native outcome leaf validator accepts receipts from that
protected source only, rechecking all expected scopes, bindings and artifact integrity.

Design an adapter boundary rather than hard-coding a particular CI vendor:

- `describe(selector, approved_recipe, inputs)` yields exact member identities,
  definition/input digest, observation capabilities and adapter version.
- `attest(run, expected_definition)` retrieves/verifies trusted runner records,
  checks native report and actual execution manifest, and returns the observed typed
  receipt; it verifies provenance or independently reproduces the work.
- `verify_receipt(receipt_ref, expected_scope, binding)` resolves the receipt from an
  approved store/issuer and returns the observed assertion result with verified artifact
  references. Native tool code performs generic scope/result checks after attestation.
  Neither API turns an arbitrary local JSON file into a trusted attestation.

Adapters are preconfigured on the trusted side (e.g. an import/module registration in
the protected validator environment or a protected controller bridge). No candidate manifest
chooses a Python module, executable or arbitrary retrieval URL. The tool should provide a
local protected filesystem store implementation and an API for controller-provided stores
and issuers; signatures may be implemented by an existing organization's attestation
system. No mandatory PKI or network service for local use. A filesystem receipt store is
only trusted if candidate execution cannot write it. The base tool does not sandbox tests
or magically authenticate file content. An adapter unable to establish provenance returns
incomplete. Trusted validators must never copy expected scope fields into results as if
they were observed.

Illustrative receipt, issued by a protected test controller after it recognizes the
native test run (digest strings abbreviated here only):

```json
{
  "version": 1,
  "receipt_id": "run-812-member-4",
  "issuer": "protected-ci/test-runner-v3",
  "proof": "fulfill-db",
  "adapter": "pytest-observations-v1",
  "adapter_digest": "sha256:<digest>",
  "definition": "sha256:<digest>",
  "candidate": "sha256:<candidate-manifest-digest>",
  "candidate_components": {
    "checkout": "git:<commit>",
    "warehouse": "git:<commit>",
    "schema": "sha256:<schema-digest>"
  },
  "environment": "sha256:<environment-manifest-digest>",
  "input_digest": "sha256:<complete-execution-input-digest>",
  "selector": "tests/test_fulfillment.py::test_confirm_fulfillment",
  "scenario": "successful-fulfillment",
  "mode": "positive",
  "run_id": "protected-ci/812",
  "started_at": "2026-12-04T12:00:00Z",
  "finished_at": "2026-12-04T12:00:01Z",
  "execution": "completed",
  "observations": [
    {
      "id": "correct-result",
      "outcome": "pass",
      "assertion_definition": "sha256:<digest>",
      "boundaries": ["execution", "persistence", "read"],
      "evidence": ["result-report"]
    },
    {
      "id": "same-identity",
      "outcome": "pass",
      "assertion_definition": "sha256:<digest>",
      "boundaries": ["admission", "execution", "persistence", "read"],
      "evidence": ["result-report"]
    },
    {
      "id": "unchanged",
      "outcome": "pass",
      "assertion_definition": "sha256:<digest>",
      "boundaries": ["persistence", "read"],
      "evidence": ["result-report"]
    }
  ],
  "artifacts": {
    "result-report": {
      "ref": "artifact://trusted-ci/812/observations.json",
      "sha256": "sha256:<digest>"
    },
    "native-log": {
      "ref": "artifact://trusted-ci/812/native.log",
      "sha256": "sha256:<digest>"
    }
  }
}
```

Receipt requirements:

- Strictly validate version, IDs, exact selector/member, scenario, mode, definition and
  input digests, scope, authoritative issuer, artifact digest/location and observation
  identities. Every observation has one completed outcome and points to inspectable
  underlying evidence. Per-observation evidence records actual/expected domain facts or
  the framework's equivalent failure detail, correlation identities (e.g. job/resource
  IDs), seed where relevant and boundary traces. Adapter verifies those records,
  including actual same-identity comparison; boundary names are not evidence by themselves.
  Preserve raw assertion failures; evidence may redact sensitive values consistently.
  Where required by an admitted capability, retain the observed scenario/effect,
  checkpoints and time/order/correlation, whole case population or enumerated sample and
  disposition (including excluded or inconclusive cases), native decision-rule digest,
  and source artifacts. External attestations identify the actual target/provider and
  independent observed state; human reviews identify the frozen subject, rubric,
  reviewer/authority, decision and evidence/rationale. A protected source verifies the
  issuer and actual observations, not just a self-issued acceptance string. The
  candidate's own success signal cannot independently establish its external effect.
  An unresolved condition, insufficient sample, unavailable authority or abstention
  is incomplete unless an independently verified required contradiction exists.
- Expected candidate is controller-resolved immutable identity. For a multi-component
  release it is the digest of a canonical manifest of **all** required component
  revisions, artifacts, relevant schemas/configuration, with immutable artifact
  references. The environment digest includes runtime image/configuration, integration
  endpoints/fixtures, relevant provider mode and other protected configuration identity;
  do not include secrets as values. Use a single digest string in the existing gate's
  candidate/environment fields. Observed components and environment must come from
  actual verified execution rather than expected arguments. A source commit is enough
  only when it identifies all candidate inputs.
- Definition digest covers normalized contract/clauses, criterion fingerprints, selected
  assertion identities and test implementation/helper bytes, adapter and runner recipe,
  fixture definitions, negative perturbation, decision/profile and compiler version.
  Execution input digest additionally covers candidate components, actual fixtures,
  environment and runner dependencies. Project trusted recipes supply transitive input
  closure; do not assume hashing one source file covers its imports or mutable service.
  Over-invalidation is safer than silent under-invalidation.
- Receipts use immutable IDs or content-addressed paths, not overwrite-per-check files.
  Duplicate distinct receipts for a required observation/run are ambiguous unless a
  protected execution plan explicitly selected one run ID; retain all attempts and
  apply preapproved retry policy. Never choose the latest or first passing result after
  inspection. A completed contradictory run is not converted to incomplete by a later
  successful retry unless the decision policy explicitly requires and verifies recovery.
- Logs, traces, screenshots, datasets and reports have access controls, redaction and
  artifact retention. Evidence references are resolved only by trusted adapters, not as
  arbitrary paths/URLs supplied by candidate files. Validate path containment, traversal,
  symlink escape, size/depth limits, invalid encodings and malformed structural data.
- Reuse only authoritative reports whose complete scoped inputs, definitions, freshness
  and policy permit it. Scheduler can deduplicate jobs before running them by full
  input key. Do not change old candidate or environment fields to make evidence reusable;
  a proof from a different component tuple is not fresh for the new integrated candidate.
  Separate receipt equivalence/reprojection in a future version only with explicit,
  trusted input equivalence policy. Initial version errs on rerun rather than relabel.

## 9. Compile into existing TSF decisions

Add the `outcomes` context (`delivery_assurance/outcomes/`) as the public feature owner: the
`contract` feature for catalog loading and admission and the `outcome_graph` feature for
compilation and publication. Extract shared generator and policy update primitives from criteria
instead of copying file handling. Receipt validation and the TSF adapter live in the focused
`phase_evidence` feature (`delivery_assurance/outcomes/phase_evidence/phase_evidence_service.py`).
The context's `commands()` registers the `outcomes` command, which `delivery_assurance/main.py`
dispatches; keep system selection in the systems owner.

Compiler input is a resolved, admitted snapshot plus a selected owning graph and
decision profile. For each applicable clause and required gate phase:

1. Resolve stable existing goal criterion claims (`CRIT-*`) and reference the owner-local
   contract location. A cross-graph criterion is referenced by stable external ID and
   source fingerprint instead of creating a duplicate normative goal in every graph.
2. Generate one direct normative leaf evaluation per distinct
   `(operation, clause, decision)`, not per possible test or per run. Its configuration
   includes exact required proof/assertion/scenario/effect and capability bindings,
   required negative controls applicable here, and a deterministic fingerprint. If multiple criteria relate to the
   same clause, link that leaf to the corresponding existing local claims; remote claim
   provenance is referenced, not structurally imported. If an existing clause cannot
   have a local parent, an operation's own generated claim is only a grouping/reference
   node, not a restated criterion.
3. Use names such as `OUTEVAL-CHECKOUT_FULFILL-DELIVER-MERGE-<id-hash>`.
   Define stable normalized slug plus full-key-derived collision-resistant hash and
   validate global uniqueness, existing item collisions and case normalization. The
   leaf's identity is stable across edits; definition fingerprint changes. All-of
   evaluation of a clause's receipts happens inside this direct validator. Do not use
   inferred/averaged TSF score for an admission requirement.
4. Reconcile generated files, links and policy entries using an explicit generation
   manifest identifying this generator and every managed item/edge. Like criteria,
   generated files carry `generated-by: delivery-assurance outcomes`. Never overwrite
   or remove a hand-written claim, criteria-generated item or another owner's graph.
   A collision is incomplete. Emit deterministic add/link/remove commands as the
   existing criteria CLI does (or expose an explicit protected reconciliation operation);
   strict lint and a generated-state check must pass before scoring. Compute proposed
   state and all preflight validation before any write; stage atomic output or fail
   without partial policy updates. Only approved retirement removes a required leaf.
5. Update each named decision with exact required OUTEVAL IDs and definition fingerprints.
   Preserve ordinary CRITEVAL entries, manually authored evaluations and unrelated
   decisions. Changes to decision/scope/exemptions also trigger protected review, and
   a verify-time compiler check rejects stale/missing/extra generated items or policy
   entries even if TruDag itself could score an older graph.
6. Make the TSF validator for `outcome_evidence` invoke native receipt checking through
   a protected store. It verifies all bindings separately and writes one existing
   JSONL completion record for the evaluation with observed candidate, fingerprint,
   environment, pass/fail/incomplete and a pointer to a detailed verified clause
   report. Return exact score 1 or 0 under the current TSF validator contract. A
   missing or inconsistent observation cannot be masked by a successful sibling
   assertion. If all bindings are interpretable, any verified contradiction yields
   fail; otherwise absent/ambiguous evidence yields incomplete. Preserve every
   binding-level diagnostic in the report; a contradictory clause with a missing
   sibling also includes the gap.

One native journey can satisfy many leaves using one verified receipt. Extra TSF leaves
represent additional exact phase/negative admission requirements, not another copy of
the underlying test. Reuse existing criterion proof reports when they meet the stronger
contract. An existing CRITEVAL may remain required alongside these new leaves during
enrollment; never silently replace it. Where outcome leaves fully cover a former
criterion evaluation, allow reviewed policy consolidation after a coverage check
demonstrates that no criterion-only obligations are lost. In particular, do not change
criteria v1 behavior to automatically run pre-release-only tests at merge; enrolled
projects can explicitly configure their phase policies and retire redundant required
leaves by reviewed migration. One goal claim remains canonical.

The completion decision needs no invented business-result score: consume the same
required outcome leaves across the selected phase graph decisions. The protected
orchestrator verifies each using `verify()` for its actual candidate/environment and
approved policy; then aggregates the exact required phase results and clause reports.
Persist a completion manifest with phase run IDs, graph/policy digests, clause-level
status, exact candidate tuple and environments. The existing gate currently verifies
one environment at a time; do not fold verification from a deployed target into a
staging environment receipt. Completion can reuse protected phase decision records
only after verifying their issuer, immutable scopes, exact policy and evidence
freshness; otherwise rerun the gate against the relevant receipts. A pre-release pass
for a different integrated candidate cannot complete this one. A release controller's
deployed-target requirement is a separate named phase if applicable.

## 10. CLI and API

Proposed CLI (all operations opt-in through a protected catalog/profile):

```sh
# Static planning, before implementing tests
delivery-assurance outcomes plan --catalog "$CATALOG" --root "$REPO" \
  --inventory "$INVENTORY" --base-contracts "$APPROVED_BASE"

# Strict executable admission on an immutable candidate
delivery-assurance outcomes admit --catalog "$CATALOG" --root "$REPO" \
  --inventory "$INVENTORY" --candidate "$CANDIDATE" --base-contracts "$APPROVED_BASE"

# Produce/check the generated outcome TSF leaves and v1 policies
delivery-assurance outcomes compile --catalog "$CATALOG" --root "$REPO" \
  --candidate "$CANDIDATE" --output "$TRUSTED_ASSURANCE" --check

# Produce the exact execution plan for the project's scheduler; not a test runner
delivery-assurance outcomes jobs --catalog "$CATALOG" --decision merge \
  --candidate "$CANDIDATE" --environment "$ENVIRONMENT" \
  --repo "$REPO" --base "$BASE" --output "$RUN_PLAN"

# Verify a selected phase by existing TSF gate against the compiled plan
delivery-assurance outcomes verify --catalog "$CATALOG" --decision merge \
  --candidate "$CANDIDATE" --environment "$ENVIRONMENT" \
  --run-plan "$RUN_PLAN" --log-dir "$LOGS"

# Verify required phase decisions (separate real environments)
delivery-assurance outcomes complete --catalog "$CATALOG" \
  --candidate "$INTEGRATED_CANDIDATE" --phase-plan "$TRUSTED_PHASE_PLAN" \
  --log-dir "$LOGS"
```

Exact argument names can be finalized at implementation. Support `--all`, explicit
systems or affected selection using the existing systems selector semantics.
Affected mode is safe for mapped Git changes, and shared/global declaration changes
select all. For a multi-artifact candidate resolve component diffs via the protected
controller and feed them to the same impact owner; missing/unmapped impact selects all
or blocks, never silently skips. A completion or release profile may require `--all`
or its declared complete cross-system journey set; explicitly selected subsets cannot
satisfy a broader decision.

`compile` defaults to preview/check; a protected authoring workflow uses `--write`
to update generated assets and policy and review the diff. `admit` checks generated
outputs are current before verification. `jobs` emits exact selectors, expected
observations, candidate/environment, input digests, dependencies, fixture references,
required controls and resource hints for an external runner. It executes no shell
from declarations. `verify` checks admitted generation and calls existing verify
logic, not a new scoring engine. Ordinary existing CLI invocations remain supported
and unchanged, including manual TSF gates; strict enrolled projects make the outcome
entry point a protected required check so direct use of a partial legacy policy cannot
be mistaken for complete outcome verification. The controller supplies a protected
snapshot of open semantic findings (§11.1) for each strict decision; missing required
finding-source data is incomplete. Include the findings' snapshot digest and applicable
finding IDs in the admission/phase decision record. Don't cache a prior green
completion without checking new applicable findings.

Typed Python interface (sketch, not an additional framework):

- `load_catalog(path, approved_context) -> Catalog`
- `admit(catalog, criteria_report, inventory, profile, baseline, findings, stage) -> Admission`
- `compile_outcomes(admission, owner, decision) -> CompiledGraphDelta`
- `plan_jobs(admission, selected_systems, decision, candidate, environment) -> ExecutionPlan`
- `evaluate_clause(compiled_leaf, receipt_store, approved_adapters, expected_scope) -> ClauseReport`
- `verify_completion(admission, approved_phase_plan, phase_results) -> CompletionReport`
- `evaluate_coverage(admission, findings, scope) -> CoverageReport` (internal/typed
  report from the existing admission owner, not a parallel gate)

Static commands return 2 for missing/malformed/prohibited/unapproved inputs; 0 means
only their declared static purpose passed. Dynamic gates preserve 0/1/2 and the
existing quiet-success convention. Keep stdout for explicitly requested machine output
or previews, diagnostics on stderr. Save admission findings, generated manifest,
selection, jobs, raw TSF logs, verified receipts and per-clause reports in the
protected artifact directory. On failure print stable system/operation/clause/phase
IDs and exact evidence/remediation pointers; report semantic contradiction separately
from infrastructure/coverage gap.

## 11. Scale and evolution

- Owner-local contracts and separate TSF graph roots avoid one enormous graph or
  central product contract file. A release journey can reference multiple owners and
  be executed once while supplying several independently required leaves. System-plan
  dependent closure handles shared producer changes; catalogs name ownership, not
  another dependency language.
- Load/validate catalog, criteria, registries and immutable input manifests once per
  selected snapshot. Index by stable operation/criterion/proof IDs and cache receipt
  verification by immutable digest within a run, not across unverified configurations.
  Compile deterministically per owner and decision. Each selected graph uses the
  existing scoring process; avoid reading unselected graph contents during dynamic
  verification except protected admission metadata needed to establish scope.
- Group execution-plan entries by complete execution key (candidate, environment,
  runner, member set, fixtures, inputs, mode). Fan out one verified report to all
  clause bindings. Never deduplicate a positive with its altered negative. The external
  scheduler handles concurrency, resource budgets, browser/DB slots, paid providers,
  sharding and retention. The gate is independent of how many runners exist.
- Explicit cheap merge and costly pre-release decisions avoid running every browser
  journey on every edit. Profiles support additional stages without changing gate
  schema. Provider compatibility/semantic evaluation can require freshness/expiry and
  additional holdout scenarios via trusted project-defined proofs; no built-in model
  semantics. Deployed acceptance remains distinct.
- Version catalog, contract, proof registry, profile, compiled manifest and receipt
  formats independently with integer versions. Unknown versions fail closed; never
  approximate. Semantic canonicalization and fingerprint domain separator include
  version; use sorted canonical UTF-8 JSON and content hashes, excluding nonsemantic
  formatting. For incompatible schema revisions provide explicit migration with dry-run,
  protected review and regenerated policies/fingerprints. Older tool versions cannot
  enforce a newer profile; controller pins tool/TSF versions.
- Keep the base JSON/receipt path dependency-free beyond the existing Python/TruDag
  environment. YAML authoring parser dependency requires the explicit decision in §3.
  Externally supplied adapters may depend on their project's native framework.
  Version adapter protocol separately; allow capabilities to extend while rejecting
  unsupported required capabilities.

### 11.1 When a green decision misses the intended outcome

An actual outcome miss after green evidence is a first-class **semantic escape**, not
necessarily a broken runner. Possible causes: the outcome/effect was absent from the
inventory, a plausible scenario or actor was omitted, the clause/rubric was wrong, the
assertion or control was insensitive, evidence was from the wrong boundary or
population, or real conditions changed since the verified scope. The last case may
be a new requirement/drift rather than a falsified old observation.

Use the existing issue/incident system, not a new requirements tracker. Record
operation, affected criterion/contract/definition digests, admitted decision and
receipts, actual candidate/environment and independently observed symptom/evidence,
expected outcome, affected effects/scenarios (or missing entries), owner and severity.
The owner/controller records a **protected open finding** scoped to the affected
contract, shared oracle/adapter and decision. This is a minimal stable issue ID,
scope/digests, disposition and evidence reference exported from the existing
incident tracker, not a second issue database. The next applicable verification
consults this finding even if its code diff is empty. Add affected owners to the
existing system selection, or select all for unknown impact; a relevant open
finding cannot be skipped by affected-path mode. Verified contradiction in currently
required scope is reported as contradiction; when the approved meaning or evidence
adequacy is disputed or incomplete, mark the relevant assurance claim incomplete.
Show historical verdict and its superseding finding separately; do not overwrite
historical evidence or silently continue to present prior green as current assurance.
An advisory risk outside claimed scope must be explicitly reviewed, never used to
hide a material escape.

Recovery:
1. Reproduce or preserve the observed miss at its actual boundary. Determine whether
   the existing contract is false, incomplete, incorrectly interpreted, or still
   true within an explicitly limited prior environment/population.
2. Identify impacted operations and shared definitions using the owner catalog and
   existing dependency closure; an unknown impact selects all or blocks. Invalidate
   affected approvals/receipt reuse; evaluate deployed/previously accepted candidates
   separately where they remain in use. The controller owns rollback, mitigation or
   release holds according to project policy.
3. Amend the authoritative goal if necessary, then the effect/scenario/expectation
   and native oracle. Add the real miss as a regression case, an appropriate
   counterexample preserving superficial success, and valid contrasting examples
   where needed. Show the former oracle missed it and the revised observation rejects
   the bad result; do not merely relabel the old receipt.
4. Re-admit reviewed semantics, recompile and rerun impacted required phases and
   controls on the actual candidate/environments. Close the open finding only with
   protected resolution references and demonstrated evidence, or a separately approved
   change narrowing the claim that remains visible as an exclusion. No magic override
   for missing semantic proof.

Track escapes by cause and affected scope, using missed outcomes to improve discovery
prompts, controls, holdouts, capability rules and profile requirements without
universalizing one project's domain logic. A periodic or trigger-based review of
authoritative real outcomes against admitted semantics is useful for changing providers,
data distributions and workflows; profile sets cadence/freshness. This is a learning
loop, not a claim that any schema can guarantee specification completeness.

## 12. Qualification and rollout

Implementation should be incremental, each stage independently releasable, with
behavioral proof before claiming enforcement:

| Stage | Deliverable and acceptance |
| --- | --- |
| 1. Static model | Before freezing v1, author contract/profile/proof fixtures for each §4.2 challenge; examine the generated coverage and decision obligations with domain owners. Strict schemas, catalog/profile, criterion-link resolution, inventory/enrollment/exclusion checks, plan versus strict admission, deterministic IDs and lock. Fixtures prove broken coverage/changed unapproved meaning cannot admit; unsupported required evidence capability cannot pass strict admission. |
| 2. Compiler | Native TSF leaves, protected generation manifest and v1 policy reconciliation. Repeat runs byte-stable; handwritten/criteria files unchanged; collisions/drift/deletions blocked. Existing gate and systems tests remain unchanged. |
| 3. Evidence | Receipt types, protected store/adapter interface, exact result interpretation, native TSF validator, one deterministic adapter/demo. Real TruDag test verifies pass, false semantic result despite technical success, unqualified negative, missing/ambiguous/skipped/stale/corrupt results/score origins, and tool exceptions. |
| 4. Decision orchestration | Reuse affected selection and verify, job plan, multicomponent candidate and completion across phase environments. Shared proof runs once; omission or old component blocks; contradictory and incomplete reports both retained. |
| 5. Pilot and challenge | Enroll one controlled operation with deterministic merge and actual integrated release journey, including wrong business result on a succeeded job and partial/preservation/recovery checks. Compare advisory outputs with existing manual review; project owner confirms scoped adequacy. Before broad enforcement, model and exercise the cross-domain counterexamples in §4.2 with representative native evidence adapters (or explicitly report unsupported capabilities), plus a semantic escape after green and its recovery. This is an expressiveness test, not evidence that every domain is supported by the first adapter. |
| 6. Enforcement | Require strict catalog/plan approval for new significant operations, strict merge and release for explicitly enrolled operations; expand coverage owner-by-owner with measured runtime and blocker data. Only claim application-wide coverage when inventory and gates cover the declared application scope. |

Regression/test matrix (use Python unittest and the existing pinned real-TruDag
integration test convention; ordinary projects keep their own test runners):

- Schema: duplicate keys/IDs, invalid versions/types (including bool-as-int), unsafe
  paths, unknown criteria/proofs/assertions, pending/decided-only criterion, missing
  decisions, unknown adapter, missing kind/N/A approval, empty selector, incorrect
  owner/dependencies, removed operation, expired exclusion, unapproved lock changes.
  YAML/JSON parity and semantic-hash stability, duplicate and ambiguous YAML values,
  unsafe YAML features; uncovered scenario/effect pairs, wrong scenario binding,
  unexplained required case/branch or unsupported capability, material unresolved
  coverage. Altered meaning invalidates approval even with identical runner output.
- Generation: stable IDs under text change but changed fingerprints; detect normalized
  collisions; changed helper/fixture/criteria/adapter/profile invalidates evidence;
  exact all-of policies, preserve hand-authored entries/other decision/criteria assets,
  approved retirement only, idempotence and interrupted preflight.
- Evidence: correct positive, same operation ID across boundaries, wrong entity despite
  succeeded job, schema-valid wrong semantic result, expected partial success and
  illegal loss of completed state; verify wrong-value controls through same assertion;
  control unexpectedly passes, fails at wrong assertion, fails setup, skips or has
  unverified technical-success precondition. No suite-level shortcut. Faults covering
  missing/duplicate outputs, stale/late effects, mutable baseline, duplicate concurrent
  effects, false fuzzy acceptance, inconclusive sample and human abstention; native
  statistical/review/temporal/external adapters must reject wrong scope/disposition.
  A mock or submission acknowledgement does not attest settlement. Verify historical
  green plus a newly recorded unresolved semantic finding remains historically green
  but cannot complete a current decision; verified incident contradiction is retained
  alongside missing evidence; changed approved meaning must be recompiled and re-proved.
- Scope and integrity: stale candidate, environment, phase, proof, scenario, definition,
  assertion, fixture, runner, component/schema and profile; missing/duplicate reports,
  forged issuer, stale score, altered artifact, invalid reference; contradictory evidence
  plus incomplete sibling reports. Empty/unsupported tool output still exit 2.
- Selectivity: producer change selects dependent owner's graph, shared/global and
  unknown path handled conservatively, explicit subset not accepted for full decision;
  one journey shares receipt across clauses/systems without rerunning. Completion rejects
  wrong phase/environment/candidate, old policy, missing release evidence and mere
  staging proof for required live acceptance.
- Compatibility: existing `python -m unittest discover -s tests -v`, examples,
  `criteria --record-check`, `criteria --emit-tsf`, v1 policies, v1 system plans, existing
  validators and manual graph-only use remain valid. A graph with no enrolled outcomes
  follows exactly its existing policy, not a synthetic empty outcome pass.

For rollout reporting, measure admitted vs significant inventory operations, declared
scenario/effect coverage and unresolved obligations, verified vs missing clauses per
phase, controls qualified, semantic escapes and causes, runtime by lane, deduplicated
jobs and stale evidence causes. Do not report permissive dry runs or a low-risk pilot as
enforcement of the full standard. Migrate one existing project via its current assurance
assets and verify the negative and stale cases on real TSF before publishing a release.

## 13. Architectural decisions to review

- YAML-first authoring (subject to strict loader dependency approval), strict JSON
  parity and a canonical versioned typed model; machine receipts remain JSON. No
  assertion DSL: stable goal IDs remain normative, owner-local clauses add precise
  traceable effect/scenario and evidence obligations.
- Mandatory, individually proved clauses; approved scenario/effect inventory,
  explicit unresolved coverage and scoped applicability, independent oracle review
  and counterexamples rather than inferring semantics or allowing weighted success
  to hide critical failures. An expressiveness challenge and post-green escape loop
  test the design's limits instead of assuming complete semantics.
- Explicit planning admission before implementation; deterministic executable merge and
  integrated pre-release evidence; completion aggregates verified phase decisions.
- Existing TSF leaves and v1 policies remain the executable decision mechanism; native
  compiler and trusted adapters supply precise receipts instead of introducing a new
  gate engine or scheduler.
- Start with protected local store and one exact native-test/observation adapter; vendor
  CI and custom domain framework support through protected adapters. Strict integrity
  and provenance, conservative cache reuse and no candidate relabeling.
- Additive enrollment, no broken pre-v1 outcome callers; strict coverage only when the
  protected profile is actually enabled. Consolidate redundant old policy leaves only
  after reviewed coverage preservation.

The review should settle the YAML loader dependency choice, initial profile, trusted
receipt adapter integration and one pilot scenario before implementation. Validate
declarative expressiveness on the cross-domain examples before freezing v1; validate
runtime capability with executable evidence before claiming support for those domains. The contract syntax may evolve through
this review; the semantics of missing evidence, required observations, negative controls,
candidate/environment scoping and reuse of existing TSF delivery decisions are the
fundamental design constraints.

## Significant asynchronous operation invariants

Significant asynchronous operations are classified as `asynchronous` in the protected contract's
`significance` list and must contain the following `concurrency` section. The protected inventory
independently lists the exact operation IDs in `asynchronous_operations` (empty for synchronous
inventories); admission rejects a mismatch even if a candidate's contract lock was regenerated. An owner reviews the
source boundary inventory and classification before approving the contract lock; the controller
must not permit candidate-controlled relabeling to exempt an operation. Existing synchronous
contracts remain unchanged. Projects discover entrypoints, queue registrations, provider adapters,
conditional publication and read projections from their respective configured static boundaries
where feasible and review unresolved boundaries explicitly.

```yaml
concurrency:
  roles:
    admission: command
    queue: {not_applicable: no durable queue; process-local operation}
    dispatch: execution
    provider: {not_applicable: no external provider}
    publication: storage
    read: projection
  lifecycle:
    initial: accepted
    states:
      accepted: immutable accepted command
      complete: conditionally published result
      stale: version superseded before publication
    transitions:
      - {from: accepted, to: complete, role: publication, condition: exact witness is current}
      - {from: accepted, to: stale, role: publication, condition: witness superseded}
  witness:
    type: FrozenExecutionWitness
    identity:
      resource-version: {type: ResourceRevision, meaning: immutable actual execution target revision}
    metadata:
      display-label: {type: string, meaning: presentation only, not identity}
  actual_use:
    roles: [dispatch, publication]
    condition: verify accepted resource and exact revision at actual use
  publication:
    condition: exact resource revision still matches the accepted witness
    transaction: check identity and publish atomically in the authoritative store
  resolver: existing resource revision owner resolves actual execution inputs
  interleavings:
    - id: before-dispatch
      pause: admission
      mutate: commit a competing resource revision
      resume: dispatch
      persistence: real isolated database
      clause: dispatch-identity
    - id: before-publication
      pause: dispatch
      mutate: commit a competing revision during computation
      resume: publication
      persistence: real isolated database
      clause: stale-publication
    - id: before-read
      pause: publication
      mutate: supersede the published revision
      resume: read
      persistence: real isolated database
      clause: projection-identity
  recovery:
    idempotency: retry uses accepted identity; durable children have stable unique keys
    replay_clause: retry-preservation
```

Each applicable role maps to an existing named observation boundary; an inapplicable role has an
explicit reviewed reason. Admission and dispatch are always required. Each interleaving binds a
separate existing invariant, identity or preservation clause; the existing gate requires paired
native controls in every enrolled phase and the protected `native-test-result-v1` capability. All
applicable roles must be represented, and native tests must observe the bound pause and resume
boundaries. Recovery binds a separate recovery clause and durable replay assertion. The declaration
and proof inputs are already included in protected lock/graph fingerprints. No looser candidate
assertion or changed identity can reuse old evidence.

The controller and reviewers must check the semantics of the declared witness, transitions,
conditional transaction, and test fixture. A field labelled `identity` does not itself prove that
it corresponds to the actual input. A role named `publication` is not itself an atomic write. Use
an explicit deterministic pause at the actual boundary, mutate via a real committed operation,
resume, and assert durable state/read identity. Do not rely on sleeps or timing luck. A deliberately
removed guard, wrong witness, stale effect or duplicate child must fail the same oracle; setup
failure alone is incomplete. The existing protected native result adapter authenticates the exact
assertion's pass/fail, candidate and oracle, not the domain semantics of its implementation.

## Resource-intensive operation safety

The authoritative, protected inventory classifies operations that read/materialize large
inputs, perform expensive computation or I/O, or otherwise risk exhausting shared worker
resources or starving unrelated work. Discovery and review of this inventory are the
controller and owner's responsibility: a caller must not infer applicability from the
presence of the candidate's declaration. Both protected `resource_intensive_operations`
and `cancellable_resource_operations` lists must exactly match the classified contracts,
and both are explicit when any resource contracts exist. A candidate removing its resource
section cannot escape the protected inventory, even if its replacement lock is generated.
The same review verifies the real resource/worker scope and cancellation applicability.

A significant resource-intensive operation adds `resource-intensive` to its existing
`significance` list and includes the following section in the existing contract, alongside
concurrency invariants if asynchronous. For example, the memory envelope here uses
project-selected values illustrating audio processing; they are not universal defaults.

```yaml
resources:
  input_processing: streaming
  workload:
    unit: input-bytes
    sizes: [1048576, 104857600, 1073741824]
    description: representative input sizes including large mixes, equivalent output format
  limits:
    memory:
      metric: memory
      unit: mib
      scope: peak aggregate execution memory including child processes
      maximum: 256
      max_growth: 32
    cpu:
      metric: cpu-time
      unit: milliseconds
      scope: cumulative execution CPU time including child processes
      maximum: 120000
      max_growth: 119000
    transfer:
      metric: io-bytes
      unit: bytes
      scope: bytes written to scratch and uploaded during execution
      maximum: 2147483648
      max_growth: 2147483648
  max_concurrent_per_worker: 1
  execution_boundary: render
  scaling_clause: resource-scaling
  admission:
    boundary: admission
    clause: worker-capacity
  responsiveness:
    operation: jobs.read
    boundary: jobs-read
    max_elapsed_ms: 250
    clause: unrelated-read
  cancellation:
    preserve_resources_until_execution_stops: true
    boundary: cancel
    release_boundary: cleanup
    clause: cancellation-lifetime
```

All boundary names reference existing operation boundaries; clause IDs reference existing
invariant or preservation clauses with both decision-phase proofs and paired negative
controls. Stable metric families/units describe a quantity, not a mandatory budget:
`memory` (bytes/mib), `cpu-time` and `elapsed-time` (milliseconds/seconds),
`io-bytes` (bytes/mib), `io-operations` and `concurrency` (count). Name each limit
and document its measurement scope (e.g. peak live heap, complete process-tree RSS,
read vs written bytes, aggregate vs per-execution). Owners choose the relevant metrics
and representative workload, not the tool. Streaming and bounded input processing require
a memory limit. All sizes are positive integers, ordered with at least two different sizes;
all metric maxima and maximum growth are nonnegative integers in the same unit. The
native oracle measures each size and checks its ceiling and the observed range
(maximum measurement minus minimum measurement) against `max_growth`. Project owners
choose meaningful scale separation and acceptable growth, including for CPU and I/O
that legitimately grow with workload; small-only or irrelevant fixtures are semantic
findings, not adequate evidence. Review the instrumentation coverage, including native
libraries and descendant processes when the contract promises aggregate memory.

For `input_processing: bounded`, the workload also declares `max_input_units` (equal to
its largest tested size) and `input_limit_clause`, with a separate native test proving
oversized input rejection before unbounded allocation or work. Streaming uses incremental
processing with declared memory growth and peak bounds; a memory assertion must exercise
the actual consumption path, not just its final result. `input_processing: not-applicable`
requires `workload.not_applicable_reason`; meaningful other scale points and limits are
still necessary. Noncancellable operations use
`cancellation: {not_applicable: "<owner-reviewed reason>"}`; the protected cancellable
inventory must independently agree.

Native proofs must separately demonstrate:

- **Scaling:** execute representative size points, measure the actual declared quantities,
  and compare both observed ceilings and growth with the protected budget. A control must
  exercise a real excessive-use variant (e.g. whole-file materialization), not fabricate numbers.
- **Admission:** saturate the worker with overlapping attempts. Measure actual concurrent
  execution and verify the configured maximum, including release of the admission permit
  at the real execution boundary. A control bypasses the admission guard.
- **Responsiveness:** while resource execution occupies the configured capacity, exercise
  the separately identified unrelated operation at its real boundary and prove successful
  completion within the project's declared latency. A control makes it contend on the
  resource/worker limit. An outcome that never finishes is not an accepted counterexample.
- **Cancellation:** request cancellation while execution actually holds resources (e.g.
  while a provider upload is paused); prove resources and admission permits remain valid
  until execution stops, then are released. A control releases while execution is still alive.
- **Bounded inputs**, when applicable: prove a larger-than-maximum input is rejected before
  execution materializes it; a control permits the oversized execution.

The resource validator requires independent assertion clauses and native pytest selectors
for each obligation, including the `native-test-result-v1` capability, observing the relevant
boundaries. Positive and negative cases use one native oracle function with distinct cases
and identical approved definition files; both must include the resource contract document
itself as a candidate-relative proof input. The protected controller verifies the exact
native test report with the existing receipt mechanism and approves changes to the budget,
oracle, scope or workload. The schema does not execute arbitrary expressions or trust
candidate-declared measurements. Static admission cannot determine that a test measures
aggregate memory, actual worker overlap, or a real cancellation path; owners must review
the instrumented implementation and assertion against the numeric contract. The proof
runner applies its existing isolation, timeouts and runner capacity restrictions. A
technical crash/exhaustion or missing observation is incomplete, not a validated negative
control. Native receipt and contract/leaf fingerprints make changed definitions stale;
the existing protected evidence and TruDag decision gate admit only complete, qualified
observations. The qualification fixture measures actual Python allocations, overlapping
thread execution, unrelated read latency, and cancellation of a worker holding a temporary
file; it does not claim measurements for any downstream product.

Last checked at: 2026-12-05T23:30:00Z


## Semantic truth boundary

The authoritative-predicate implementation described in the README supersedes
any interpretation of native test completion alone as proof of business truth.
A clause is proven only for its independently reviewed finite case domain, with
versioned, protected executable oracle and observation adapter, actual correlated
execution and readback, target-specific control validation, and complete approved
requirements scope. A native receipt remains a lifecycle observation; a generic
test failure is not itself a proven semantic contradiction. See
[authoritative predicate evidence](../README.md#authoritative-predicate-evidence-what-a-proven-outcome-means)
for the wire schema, trusted controller contract and explicit limits.
