# Native Outcome Contracts

**Status:** proposed for review; no implementation or enforcement yet.  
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

This is a general-purpose feature, not an Aether or Factory-specific verifier. Web, worker,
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
| `delivery_assurance_criteria.py`: `scan`, `evaluate`, `Criterion`, `Link`, `Check` | Find stable goal IDs, test markers and declared checks; report unknown/unlinked criteria; distinguish pending and decided requirements; maintain criterion lock. | Reuse the same report/index to resolve criteria and evidence references. Do not parse goals or test annotations again. |
| `criterion_fingerprint`, `emit_tsf`, `refresh_policy` | Hash criterion and linked test files/declarations; emit normative `CRIT-*` claims and `CRITEVAL-*` leaves; update one decision's generated entries. | Extract a shared generation/policy reconciliation primitive; outcome compiler emits only outcome-specific leaves and links to existing claims. Preserve hand-written claims and all unrelated required evaluations. |
| `record_check`, `check_result` | Record declaration, candidate, exit code and log fingerprint; check freshness. | Keep existing API and evidence format for existing criteria. A coarse whole-check exit code alone is not sufficient outcome evidence; a typed outcome receipt references this check and identifies specific observations. |
| `delivery_assurance_systems.py`: `load_plan`, `affected`, `changed_paths` | Strict v1 system plan, independent graph roots, path impact plus transitive consumers, fail-safe all selection for global/unmapped paths or empty diff. | Reuse these primitives for contract selection and graph partition; associate operation ownership with a plan system, not a second dependency graph. |
| `delivery_assurance.py`: `required_evaluations`, `verify`, `check_evaluation` | Explicit decision evaluation IDs and definition fingerprints; lint and score; require direct score and exactly one matching observed completion result, candidate and environment. | Reuse unchanged v1 policy and validator-result envelope. Native outcome leaf validator verifies typed proof receipts before appending completion result. |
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

Use strict JSON v1 for the interchange format, consistent with policies and system plans
and requiring no new dependency. A project can author JSON directly or generate it from
another format with its existing tooling. Do not extend the criteria module's limited
YAML parser to implement general YAML. Publish JSON Schema for editor support; the
tool also validates semantic references and trust constraints without runtime dependencies.

Illustrative catalog (paths relative to catalog directory):

```json
{
  "version": 1,
  "profile": "integrated-product-v1",
  "system_plan": "system-plan.json",
  "operations": {
    "checkout.fulfill": {
      "system": "checkout",
      "contract": "checkout/outcomes/fulfill.json",
      "anchors": ["src/checkout/fulfill.py"]
    }
  },
  "proof_registries": ["checkout/proofs.json", "shared/proofs.json"],
  "exclusions": []
}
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

Example: a generic order fulfillment action must publish the correct asset while retaining
previously approved state. The example is illustrative, not a prescribed domain model.

```json
{
  "version": 1,
  "operation": "checkout.fulfill",
  "owner": "checkout",
  "entrypoint": "Confirm fulfillment for an order",
  "significance": ["customer-visible", "durable"],
  "boundaries": {
    "admission": "POST /orders/{id}/fulfillment",
    "execution": "fulfillment worker",
    "persistence": "order and fulfillment records",
    "read": "GET /orders/{id}",
    "presentation": "order detail screen after refresh"
  },
  "clauses": [
    {
      "id": "deliver",
      "kind": "outcome",
      "expect": "The caller sees the correct complete fulfillment for this order.",
      "criteria": ["fulfillment.SC1"],
      "proofs": {
        "merge": [{"proof": "fulfill-db", "assertion": "correct-result"}],
        "pre-release": [{"proof": "fulfill-browser", "assertion": "correct-result"}]
      },
      "negative": [{"proof": "fulfill-db-wrong", "assertion": "correct-result",
                    "against": "fulfill-db"}]
    },
    {
      "id": "identity",
      "kind": "invariant",
      "expect": "Admission, execution, persisted result, read and screen refer to the same order and fulfillment.",
      "criteria": ["fulfillment.SC1"],
      "proofs": {
        "merge": [{"proof": "fulfill-db", "assertion": "same-identity"}],
        "pre-release": [{"proof": "fulfill-browser", "assertion": "same-identity"}]
      },
      "negative": [{"proof": "fulfill-db-wrong", "assertion": "same-identity",
                    "against": "fulfill-db"}]
    },
    {
      "id": "partial",
      "kind": "partial",
      "expect": "A partial result is visible as partial; completed items stay available; retry completes missing items.",
      "criteria": ["fulfillment.SC2"],
      "proofs": {
        "merge": [{"proof": "fulfill-db-partial", "assertion": "partial-and-retry"}],
        "pre-release": [{"proof": "fulfill-browser-partial", "assertion": "partial-and-retry"}]
      },
      "negative": [{"proof": "fulfill-db-bad-partial", "assertion": "partial-and-retry",
                    "against": "fulfill-db-partial"}]
    },
    {
      "id": "preserve",
      "kind": "preservation",
      "expect": "The approved previous selection and unrelated orders remain unchanged.",
      "criteria": ["fulfillment.SC3"],
      "proofs": {
        "merge": [{"proof": "fulfill-db", "assertion": "unchanged"}],
        "pre-release": [{"proof": "fulfill-browser", "assertion": "unchanged"}]
      },
      "negative": [{"proof": "fulfill-db-overwrite", "assertion": "unchanged",
                    "against": "fulfill-db"}]
    }
  ]
}
```

- `operation` is stable, globally unique within the assurance root; `owner` must
  match the catalog's registered owner. An operation can be renamed only via reviewed
  replacement/retirement. A clause ID is unique within its operation; full stable key is
  `(operation, clause)`. These are not test names or display labels.
- `entrypoint`, `expect` and boundary descriptions are normative human-readable text;
  the tool does not evaluate them. `kind` supports outcome, invariant, preservation,
  partial, failure, recovery and identity; the profile may require specific kinds.
  Multiple clauses of a kind are allowed; project-specific classifications can be
  supplementary metadata. All applicable clauses are mandatory; no weights or averaging.
- The profile requires at least an outcome and an identity/invariant, and explicit treatment
  of preservation, partial/failure and recovery. If a kind or boundary genuinely does not
  apply, use an explicit `not_applicable` entry with a reason and owner approval reference.
  For example a pure calculation cannot yield durable partial state; its malformed inputs
  still need negative evidence. Missing entries are not N/A.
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
`adapter` is a protected, versioned adapter identity. Selectors identify exact native
tests or named declared checks. Parameterized cases resolve to exact case IDs; broad
selectors require a trusted enumeration with precise expected members and no empty
selection. Criteria links must resolve to existing scanner markers or declared
`Check.proves` mappings, not just repeated IDs in the registry. For a framework without
marker scanning, a declared check can provide the link; the adapter must still prove the
specific scenario. Validate assertion IDs and boundary IDs against their declarations.
Proof definitions include relevant test helpers, fixture and adapter inputs; protected
runner recipes supply their full input manifests and environment identities.
`resource_profile` is a scheduling hint resolved by the project's controller, not
a new scheduler or authority to allocate resources.

Two adapter capabilities are sufficient initially:

- **Exact native-test results:** collect identity and completed result of a named test
  or parameterized case using native output/reporting. If the entire named test is one
  assertion boundary, the test identity itself can be the assertion ID.
- **Named observations:** ordinary tests use framework-native assertions and, where
  necessary, thin reporting hooks to identify assertion/checkpoint results and observed
  facts. This supports multiple clause bindings from one test journey without requiring
  reruns or duplicating assertions. A check adapter may wrap a declared check and verify
  its structured observations and underlying log hashes.

A test framework plugin, browser harness, custom simulator or externally adjudicated
review protocol can implement the same receipt boundary. Projects may add adapters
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
| Merge verification | Focused deterministic evidence for every clause assigned here; qualified controls. | Exact merge candidate satisfies merge requirements. |
| Pre-release verification | Integrated candidate evidence for every clause assigned here; full required observation paths, variants and applicable recovery, plus qualified controls per policy. | Exact integrated candidate satisfies release requirements in that verification environment. |
| Completion | All required phase decisions for the same admitted integrated candidate are checked, and any separately required deployed acceptance is checked against its actual environment. | The requested end-to-end delivery decision is demonstrated; no required clause or phase is missing. |

For the integrated-product profile all applicable clauses require both merge and
pre-release bindings by default, even where the latter share one journey. Merge checks
may use deterministic provider fixtures and focused integration boundaries; release
must demonstrate an actual product journey and identities across all applicable
boundaries. A controlled provider substitute is allowed, but replacing the persistence,
projection or UI path that the claim requires is not. Provider-schema compatibility
and semantic result quality remain separate goals/clauses, whose fixtures and thresholds
are owned by the project.

Reviewers confirm semantics at planning, check implementation and fixture/negative
adequacy before merge, and review proposed changes or exemptions. The trusted controller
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

1. Require at least one admitted negative binding for every applicable clause, qualified
   on merge. The positive and negative selector pair use the **same assertion boundary**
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
4. Require the exact targeted assertion to produce a **verified failure** on the control.
   Wrong assertion, initialization crash, timeout, zero test collection, skip, expected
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

The receipt stores raw status (negative expected failure) separately from interpreted
qualification (pass). A real business result that is legitimately partial may pass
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

Add `delivery_assurance_outcomes.py` as the public feature owner (catalog/compile/admission).
Extract shared generator and policy update primitives from criteria instead of copying
file handling. Receipt validation and TSF adapter can live in a focused
`delivery_assurance_outcome_evidence.py` module. Keep CLI and parser dispatch in the
current `delivery_assurance.py`; keep system selection in the systems owner.

Compiler input is a resolved, admitted snapshot plus a selected owning graph and
decision profile. For each applicable clause and required gate phase:

1. Resolve stable existing goal criterion claims (`CRIT-*`) and reference the owner-local
   contract location. A cross-graph criterion is referenced by stable external ID and
   source fingerprint instead of creating a duplicate normative goal in every graph.
2. Generate one direct normative leaf evaluation per distinct
   `(operation, clause, decision)`, not per possible test or per run. Its configuration
   includes exact required proof/assertion/scenario bindings, required negative controls
   applicable here, and a deterministic fingerprint. If multiple criteria relate to the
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
be mistaken for complete outcome verification.

Typed Python interface (sketch, not an additional framework):

- `load_catalog(path, approved_context) -> Catalog`
- `admit(catalog, criteria_report, inventory, profile, baseline, stage) -> Admission`
- `compile_outcomes(admission, owner, decision) -> CompiledGraphDelta`
- `plan_jobs(admission, selected_systems, decision, candidate, environment) -> ExecutionPlan`
- `evaluate_clause(compiled_leaf, receipt_store, approved_adapters, expected_scope) -> ClauseReport`
- `verify_completion(admission, approved_phase_plan, phase_results) -> CompletionReport`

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
- Do not add a runtime dependency for JSON or unit tests; existing Python/TruDag
  requirements stay intact. Externally supplied adapters may depend on their project's
  native framework. Version adapter protocol separately; allow capabilities to extend
  while rejecting unsupported required capabilities.

## 12. Qualification and rollout

Implementation should be incremental, each stage independently releasable, with
behavioral proof before claiming enforcement:

| Stage | Deliverable and acceptance |
| --- | --- |
| 1. Static model | Strict schemas, catalog/profile, criterion-link resolution, inventory/enrollment/exclusion checks, plan versus strict admission, deterministic IDs and lock. Fixtures prove broken coverage/changed unapproved meaning cannot admit. |
| 2. Compiler | Native TSF leaves, protected generation manifest and v1 policy reconciliation. Repeat runs byte-stable; handwritten/criteria files unchanged; collisions/drift/deletions blocked. Existing gate and systems tests remain unchanged. |
| 3. Evidence | Receipt types, protected store/adapter interface, exact result interpretation, native TSF validator, one deterministic adapter/demo. Real TruDag test verifies pass, false semantic result despite technical success, unqualified negative, missing/ambiguous/skipped/stale/corrupt results/score origins, and tool exceptions. |
| 4. Decision orchestration | Reuse affected selection and verify, job plan, multicomponent candidate and completion across phase environments. Shared proof runs once; omission or old component blocks; contradictory and incomplete reports both retained. |
| 5. Pilot | Enroll one controlled operation with deterministic merge and actual integrated release journey, including wrong business result on a succeeded job and partial/preservation/recovery checks. Compare advisory outputs with existing manual review; project owner confirms adequacy. |
| 6. Enforcement | Require strict catalog/plan approval for new significant operations, strict merge and release for explicitly enrolled operations; expand coverage owner-by-owner with measured runtime and blocker data. Only claim application-wide coverage when inventory and gates cover the declared application scope. |

Regression/test matrix (use Python unittest and the existing pinned real-TruDag
integration test convention; ordinary projects keep their own test runners):

- Schema: duplicate keys/IDs, invalid versions/types (including bool-as-int), unsafe
  paths, unknown criteria/proofs/assertions, pending/decided-only criterion, missing
  decisions, unknown adapter, missing kind/N/A approval, empty selector, incorrect
  owner/dependencies, removed operation, expired exclusion, unapproved lock changes.
- Generation: stable IDs under text change but changed fingerprints; detect normalized
  collisions; changed helper/fixture/criteria/adapter/profile invalidates evidence;
  exact all-of policies, preserve hand-authored entries/other decision/criteria assets,
  approved retirement only, idempotence and interrupted preflight.
- Evidence: correct positive, same operation ID across boundaries, wrong entity despite
  succeeded job, schema-valid wrong semantic result, expected partial success and
  illegal loss of completed state; verify wrong-value controls through same assertion;
  control unexpectedly passes, fails at wrong assertion, fails setup, skips or has
  unverified technical-success precondition. No suite-level shortcut.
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

For rollout reporting, measure admitted vs significant inventory operations, verified
vs missing clauses per phase, controls qualified, runtime by lane, deduplicated jobs
and stale evidence causes. Do not report permissive dry runs or a low-risk pilot as
enforcement of the full standard. Migrate one existing project via its current assurance
assets and verify the negative and stale cases on real TSF before publishing a release.

## 13. Architectural decisions to review

- JSON strict declarative contract and separate receipt formats instead of a new DSL;
  stable goal IDs remain normative, owner-local clauses add precise traceable evidence
  obligations.
- Mandatory, individually proved clauses; declared applicability and counterexamples
  rather than inferring semantics or allowing weighted success to hide critical failures.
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

The review should settle the initial profile, the trusted receipt adapter integration
and one pilot scenario before implementation. The contract syntax may evolve through
this review; the semantics of missing evidence, required observations, negative controls,
candidate/environment scoping and reuse of existing TSF delivery decisions are the
fundamental design constraints.
