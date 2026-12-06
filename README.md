# Delivery Assurance Tool

`delivery-assurance` gates a merge, rollout, or other delivery decision on the exact evaluation IDs declared in a policy. It runs strict graph lint and scored validation with the Eclipse Trustable Software Framework. Each required evaluation must have both a direct `trudag` score and a completed validator result scoped to the expected candidate, evaluation definition, and environment. [Eclipse TSF architecture](https://pages.eclipse.dev/eclipse/tsf/tsf/model/architecture.html)

| Exit | Meaning |
| --- | --- |
| 0 | Every required evaluation passed. Both output streams are empty. |
| 1 | At least one required evaluation recorded a verified contradiction. |
| 2 | The decision is incomplete. Examples include a tool error, invalid policy, missing or duplicate entries, stale evidence, or a skipped evaluation. |

Once both tool commands succeed and their output can be read, a verified contradiction takes precedence over incomplete evaluations. The gate reports both. A strict lint failure or unusable tool output blocks scoring or interpretation and returns 2. CI should block on either nonzero status.

## Install

The wrapper supports Python 3.11+ and uses PyYAML for strict Outcome Contract authoring (legacy gate commands remain standard-library-only). Install it from the versioned Git release. Install the `trudag` CLI separately. The integration test uses Eclipse TSF tag `v2026.01.28-01` (`trustable` version `2026.1.28.post1`), tested with Python 3.12.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install 'git+https://github.com/brennhill/delivery-assurance-tool.git@v0.4.0'
python -m pip install 'git+https://gitlab.eclipse.org/eclipse/tsf/tsf.git@d77dcb1953b568445ca246d2932c073b0b70f934'
```

From a source checkout, `python3 delivery_assurance.py --help` also works. Use `--trudag /absolute/path/to/trudag` if the trusted executable is outside your `PATH`. Pin the gate and TSF revisions in CI and validate upgrades against your graph.

## Onboard with agent skills

Install the two [Agent Skills](https://agentskills.io/specification) from your application repository. The skills installer prompts for the target coding assistant. [Skills installer documentation](https://github.com/vercel-labs/skills#install-a-skill)

```sh
npx skills add brennhill/delivery-assurance-tool
```

For manual installation, copy both skill directories into your assistant's project skills directory.

1. Invoke [`map-subsystems`](skills/map-subsystems/SKILL.md) at the application root or name a subsystem, such as Jobs. Confirm its immediate children and iterate down that branch. The shared system plan retains dependencies to consumers in other branches.
2. Invoke [`onboard-subsystem-assurance`](skills/onboard-subsystem-assurance/SKILL.md) for one mapped subsystem, such as Job Recovery. The owner works through a concrete failure scenario before the agent proposes a guarantee. The skill then guides the first executable claim and checks that a contradiction and stale evidence both block the gate.

The CLI and `trudag` use the [same install steps](#install). Begin with one locally runnable subsystem. Affected and full-application decisions require completed setup for every selected subsystem. Use your protected review workflow for decisions that change a guarantee or its required evidence.

## Run locally

From a source checkout, run the [synthetic example](examples/demo.py) with Git and `trudag` on `PATH`. The first command exits 0 with silent gate output. The second exits 1 and points to the demonstration evidence and raw score log.

```sh
python3 examples/demo.py "$(mktemp -d)/pass"
python3 examples/demo.py "$(mktemp -d)/fail" --outcome fail
```

For an existing TSF Git checkout, use the same gate invocation locally and in CI.

```sh
delivery-assurance \
  --workspace /trusted/assurance-case \
  --policy /trusted/policies/delivery.json \
  --decision merge \
  --candidate "$EXPECTED_CANDIDATE" \
  --environment "$EXPECTED_ENVIRONMENT" \
  --log-dir /trusted/artifacts/delivery-assurance
```

The gate runs `trudag manage lint --fail-on-error` followed by `trudag score --validate --dump PATH` in the TSF checkout. Set `--timeout` to change the 300-second limit per command. Each run gets a fresh log directory containing the full merged stdout and stderr for each attempted command, the score dump, and any validator results. The gate reports only actionable failures to stderr, sorted by stable evaluation ID. Decision-wide failures use `@gate`. Where available, diagnostics include evidence and log locations.

## Verify an application or selected systems

An application can have several assurance graphs, one for each independently owned system or bounded context. Within a graph, the decision policy selects the required evaluations. `trudag` lints and scores the entire graph in that workspace. Give each system an independent TSF Git root to limit execution. An ordinary subdirectory inside a shared Git checkout resolves to the enclosing graph.

Create a versioned [system plan](examples/system-plan.json) next to your trusted assurance workspaces. Give each system an independent `workspace`, a `policy` file, and a named `decision`. Workspace and policy paths resolve relative to the plan. The `paths` list maps source paths to the system that owns their assurance. Use literal repository-relative file or directory prefixes, with no trailing slash or glob. A path can belong to several systems. `depends_on` lists systems whose changes can affect this system. Include shared contracts, migrations, and cross-system behavior in the plan and in the appropriate graph policies.

Use the [same install steps](#install) for all run modes. In the commands below, `PLAN` points to the trusted system plan, `REPO` to the application Git checkout, and `CANDIDATE` and `BASE` to the immutable Git commits supplied by CI. `BASE` should be the trusted baseline for your decision, such as the approved merge base or the deployed commit. Set `ENVIRONMENT` to the verification environment recorded by your validators and `LOGS` to the artifact directory for this job.

```sh
# Local investigation of one context. Repeat --system to select several.
delivery-assurance systems --plan "$PLAN" --system billing \
  --candidate "$CANDIDATE" --environment "$ENVIRONMENT" --log-dir "$LOGS"

# CI check for a candidate and its downstream impact.
delivery-assurance systems --plan "$PLAN" --repo "$REPO" --base "$BASE" \
  --candidate "$CANDIDATE" --environment "$ENVIRONMENT" --log-dir "$LOGS"

# Application-wide check, for example as a promotion decision.
delivery-assurance systems --plan "$PLAN" --all \
  --candidate "$CANDIDATE" --environment "$ENVIRONMENT" --log-dir "$LOGS"
```

In the example, a Billing change runs Billing and Checkout and skips the Media workspace. A Media change runs Media only. The comparison uses the two committed trees, and a move includes its old and new paths. A match in `global_paths`, an unmapped path, or an empty diff selects every system. Include the source locations that define your scope and assurance policies in `global_paths` so edits to those inputs trigger an application-wide check. Missing commit objects or invalid plans block the affected run.

`--system` runs exactly the named contexts. Affected mode adds transitively downstream contexts before running the selected graphs. A partial pass provides evidence for the selected systems. Use `--all` when the decision requires a fresh application-wide check. Each invocation uses one expected candidate and environment for its selected systems. Use separate CI invocations when evidence is scoped to different environments. Selection and full tool logs are saved under `--log-dir`. On the terminal only failures appear, sorted by system and evaluation ID, with the same exit codes as the single-graph command. A verified contradiction takes precedence over incomplete evidence across selected systems. The cost of scoring depends on the selected graphs. Unselected graphs launch no `trudag` commands.

## Policy and validator results

The [example policy](examples/policy.json) has integer `version` 1 and a `decisions` object. Each decision maps an explicit, nonempty set of evaluation IDs to trusted fingerprints in the form `sha256:<64 lowercase hex digits>`. Use normative leaf statements with direct validators. Derive each fingerprint from the inputs that define that evaluation, including its check implementation and relevant configuration or fixtures. Change the fingerprint when those inputs change, even if the statement ID stays the same.

A trusted validator verifies evidence using the project's existing verifier. At the end of its evaluation, it appends a JSON line to the fresh path supplied by the gate in `DELIVERY_ASSURANCE_RESULTS_FILE`. Without that environment variable, a validator can still support standalone `trudag score` by returning its score as usual. The [synthetic validator](examples/tsf/.dotstop_extensions/validators.py) shows the append and score contract.

```json
{
  "id": "EVAL-001",
  "candidate": "demo-build-1701",
  "fingerprint": "sha256:<evaluation definition digest>",
  "environment": "demo-runner-image-v1",
  "outcome": "pass",
  "evidence": "artifact://demo/readiness-report.json"
}
```

Append the object as one JSON line. Report `pass` or `fail` only after verifying a completed outcome against its underlying evidence. Include an evidence location the operator can inspect. Emit `skipped` or `incomplete` for those outcomes, or emit nothing when validation cannot complete. The candidate, fingerprint and environment must describe the **observed evidence**. Copying expected values into the result would defeat scope checking. An unchanged scope permits reuse of an already verified receipt when the project's evidence policy allows it.

The gate expects an exact score of 1 for `pass` and 0 for `fail`, with score origin `Validator` or `Validator with References`. It requires exactly one score and one completion record for each required evaluation. `trudag` can exit 0 after a validator exception or when an evaluation scores zero, and evaluating or relinking a statement does not refresh its evidence.

## Link requirement criteria to tests

`delivery-assurance criteria` checks that every success criterion in your requirement documents has a stable ID and at least one test that proves it. It is a static scan with no subprocesses and no dependencies; on a repository with thousands of test files it runs in well under a second.

In each document, criteria are the top-level list items under the `Success criteria` heading. Each one starts with an ID whose prefix is the document's file name (its slug) and whose number never changes:

```markdown
## Success criteria

- **[notifications.SC1]** A user sees a new notification within five seconds.
- **[notifications.SC2]** (pending: the delivery worker is not built yet) Failed deliveries retry.
```

Tests link to criteria in any of these forms. A test can name several IDs.

```python
@pytest.mark.criterion("notifications.SC1", "notifications.SC2")   # primary form for pytest
def test_delivery(): ...

def test_inbox():
    """Criterion: notifications.SC1"""
```

```ts
// criterion: notifications.SC1
it("shows new notifications", () => { /* ... */ });
```

A criterion can also be proved by a **named check** or settled by a **recorded decision**.

Declare checks in an evidence manifest (`assurance/evidence.yaml` by default, `--evidence` or the `evidence` setting to change it). It is JSON or this small YAML subset: top-level `key: value` pairs and a `checks:` list whose values are scalars, inline lists or block lists of scalars.

```yaml
version: 1
results: assurance/results        # where recorded runs live (default)
checks:
  - id: make-check
    kind: gate                     # gate | smoke | ci-check
    command: make check            # the exact command or make target
    lane: merge
    proves: [goal.SC6]
```

A decision goes right after the ID: `**[schema.SC6]** (decision: Brenn, 2026-11-28, https://github.com/org/repo/pull/12)`. The record is a URL or a repository file; a file must exist. A URL is checked for form only, since the scan never uses the network. A decided criterion needs no test and is counted on stderr.

Register the pytest marker (`markers = ["criterion(id): success criterion this test proves"]`) if you run pytest with `--strict-markers`.

| Finding | Meaning |
| --- | --- |
| `missing-id` | A criterion list item has no ID. |
| `wrong-prefix` | The ID prefix is not the document's slug. |
| `duplicate-id` | Two criteria share an ID, in one document or across documents. |
| `unlinked` | No test links an active criterion. |
| `pending-without-reason` | `(pending)` without `: <reason>`. Pending criteria with a reason are listed on stderr and do not fail. |
| `unknown-id` | A test or a declared check names an ID no criterion has. |
| `check-incomplete`, `check-kind`, `duplicate-check` | A check lacks one of `id`, `kind`, `command`, `lane`, `proves`; has another kind; or reuses an id. A malformed manifest exits 2. |
| `decision-incomplete`, `decision-record-missing` | A decision lacks approver, ISO date or record, or its record file does not exist. |
| `unrecorded`, `changed`, `retired` | The criterion is new, its text changed under the same ID (a silent renumbering or rewording), or it was removed, compared with the committed lock file. Make the tests follow, then run `--write-lock`. |

Exit 0 means clean, 1 means findings (printed to stderr), 2 means invalid configuration. The lock file (`criteria.lock.json` by default) records a digest of each criterion's text; commit it with the documents. `--no-lock` turns renumbering detection off.

Configure paths with flags or a JSON file passed as `--config`, with the keys `docs`, `exclude`, `tests` (glob lists), `section`, `id_pattern` (a regex with a named group `id` and an optional group `slug`) and `lock`. In commit hooks, pass `--changed <paths>`: the command exits 0 at once unless a document, test or the lock changed, and otherwise scans everything.

```sh
delivery-assurance criteria --root . --config criteria.json --changed $(git diff --name-only --cached)
```

### Emit TSF claims from criteria

`--emit-tsf DIR` writes one claim (`CRIT-<ID>.md`) and one leaf evaluation (`CRITEVAL-<ID>.md`) per active criterion into a TSF workspace. The evaluation lists the linked tests as evidence (`type: criterion_tests`) and references their files. Its configuration carries a fingerprint over the criterion text and the linked test files; `delivery_assurance_criteria.criterion_fingerprint` computes the same value for your trusted validator. With `--policy FILE [--decision merge]` the command also replaces the generated `CRITEVAL-*` entries of that decision with the current fingerprints, so editing a criterion or its tests makes old evidence stale at the gate.

A criterion proved by checks gets an evaluation of type `criterion_evidence` that lists each check with its recorded-result path. Record each run where the check executes:

```sh
make check > check.log 2>&1; status=$?
delivery-assurance criteria --record-check make-check --candidate "$(git rev-parse HEAD)" --exit-code $status --log check.log
```

The record holds the check's declaration, the candidate, the exit code and the log's fingerprint. `delivery_assurance_criteria.check_result(root, results, check, candidate)` gives your trusted validator `pass`, `fail` or `incomplete`. An absent record, another candidate, a changed declaration or a log that no longer matches its fingerprint is `incomplete`, so stale evidence never passes. Decided and pending criteria get no evaluation.

Generated files carry `generated-by: delivery-assurance criteria` in their front matter. Only those files are rewritten or removed; a hand-written claim with the same name stops the run with exit 2. The command prints the `trudag manage add-item`, `create-link` and `remove-item` commands for new and retired items; run them in the workspace to update the graph.

## CI/CD integration and trust boundary

Run the gate as a required job or promotion step under a trusted workflow or deployment controller. Keep its exit status, and retain the entire log directory as a build artifact on both success and failure. Raw validator and tool logs inherit the sensitivity of the input evidence. Apply the same access controls and retention rules to the logs.

Supply the policy, TSF checkout and its validator code, the expected immutable candidate identity, and the expected environment from a protected source outside candidate-controlled execution. The TSF checkout may be a separate repository from the candidate. Use the CI controller's resolved checkout identity or an immutable artifact digest for the candidate and an authoritative environment identifier for the execution context.

Treat candidate-produced reports as inputs to verification. A trusted validator must verify their provenance, identity and result against a trusted producer or independently reproduce the check before it emits a completed result. Keep the trusted workspace, executable, environment, and run directory unwritable by candidate jobs and processes. The wrapper compares scope fields and outcomes, and does not authenticate an issuer, verify signatures, or isolate executed code. A plain receipt or CI exit code alone cannot establish evidence provenance.

## Test

```sh
python3 -m unittest discover -s tests -v
```

With `trudag` on `PATH` or `TRUDAG_TEST_CLI` set to its executable, the suite also checks a real TSF graph. It exercises a fresh pass, a verified contradiction, a validator exception, and stale evidence after relinking.

## Outcome Contracts

The native [Outcome Contracts design](docs/OUTCOME-CONTRACTS-PROPOSAL.md) adds
owner-local contracts for observable business operations. The tool compiles a
protected inventory, explicit effect/scenario/clause/criterion bindings and
positive/negative controls into existing TSF decisions. Executable assertions
remain ordinary native tests; declarations never contain shell commands or a new
assertion language. JSON and strict YAML resolve to the same normalized model.

```sh
delivery-assurance outcomes plan --catalog outcomes/catalog.yaml --root .
delivery-assurance outcomes lock --catalog outcomes/catalog.yaml --root .
delivery-assurance outcomes admit --catalog outcomes/catalog.yaml --root . \
  --inventory "$PROTECTED_INVENTORY" --approved-lock "$APPROVED_LOCK" --findings "$PROTECTED_FINDINGS"
delivery-assurance outcomes jobs --catalog outcomes/catalog.yaml --root . \
  --decision merge --candidate "$CANDIDATE" --environment "$ENVIRONMENT"
delivery-assurance outcomes compile --catalog outcomes/catalog.yaml --root . --decision merge
```

The lock is a preview, not approval. Admission requires an independently approved
exact operation inventory, definition lock (including profile and anchors), and
a fresh findings document with an empty `open` list. `plan` can report missing
native selectors; `jobs` and `compile` refuse them. None of these commands claims
business verification.

### Protected profiles and system selection

The built-in `deterministic-pilot-v1` profile remains available. For a product
profile, provide `--profile` with an independently approved YAML/JSON declaration;
the catalog must name the exact profile ID. Example:

```yaml
version: 1
id: product-read-v1
phases: [merge, pre-release]
obligations:
  delivered-result: {kind: outcome, boundary: read, capability: native-test-result-v1}
  durability: {kind: preservation, boundary: persistence}
capabilities:
  native-test-v1: [native-test-result-v1]
```

A named obligation selects clauses by kind and/or scenario, and optionally
requires all paired positive/control proofs to observe a boundary and declare a
registered capability. Each operation must satisfy it or carry an explicit
`dispositions: [{obligation: durability, status: not_applicable, reason: ...,
approval: ...}]` entry included in the reviewed lock. An `unresolved` disposition
blocks; approval references are not self-authenticating. The controller registers
capability verifiers with its `ProtectedFileEvidence`; undeclared/unsupported or
unverified capabilities remain incomplete. This version supports whole-operation
dispositions; scoped dispositions and inventory exclusions are not silently
accepted.

`outcomes affected` takes the same protected admission inputs, plus
`--system-plan PLAN --base COMMIT --revision COMMIT`. It reuses the existing
system graph's conservative impact selection and broadens selection for declared
proof dependencies, definition files and operation anchors. The controller can use
`select_affected` to produce the selected admitted operation view and then
`plan_jobs`/`verify_phase`. An empty selection is not a passing business outcome. Selected views cannot certify
full-inventory completion; pre-release/full decision aggregation requires the fully
admitted inventory. Changes to catalog/contract/proof declarations select all owners.

### Business completion enforcement

An independently approved profile may specify `completion_required: true`. Each significant
operation then adds the following to its existing contract (illustrative identifiers):

```yaml
enforcement:
  version: 1
  terminal:
    success: ["src/orders.py#complete"]
    incomplete: ["src/orders.py#retain_and_retry"]
    predicate: "src/orders.py#validate_completion"
    publisher: "src/orders.py#publish"
    witness: "src/orders.py#_VerifiedCompletion"
    writes: ["src/orders.py#commit_complete"]
    boundary: read
    clauses:
      outcome: complete
      partial: partial
      failure: failure
      recovery: recovery
      preservation: preserve
      cancelled: cancelled
      superseded: superseded
```

These clause IDs must refer to the respective existing kinds (cancelled and superseded are
distinct failure clauses; operations that cannot be cancelled/superseded prove no such
terminal escape). All completion-effect write APIs are listed under writes. All positive and control
bindings observe the declared terminal boundary and require the verified native-test capability;
controls use parameter variants of the same native oracle. An atomic operation's partial
clause can prove that partial writes cannot escape. The protected profile cannot waive
completion by a candidate-selected disposition. Other enforcement mechanisms remain outside
this schema until independently approved.

The existing `outcomes plan` command exposes normalized `completion` bindings with a
definition digest (not evidence). The protected controller runs its language-specific static
adapter on the actual candidate, discovers terminal entrypoints, and checks the
validator-to-witness-to-publisher flow. The protected findings file for admission includes
`completion: {operation-id: binding-definition-digest}` only for evaluated bindings and
records open failures normally. Omitting or reusing the wrong binding digest blocks admission.
The controller must independently bind the findings to the exact analyzed candidate and scope;
a digest of a declaration alone is not evidence of source correctness. The existing approved
lock, proof definitions, native receipts and direct TSF leaves retain authority. Source
discovery and runtime implementation belong to the consuming project's standards and owner.

### Significant asynchronous operations

A protected inventory and approved owner contract must classify significant asynchronous
operations with `significance: [asynchronous, ...]`; the protected inventory's
`asynchronous_operations` list independently must match. They must include `concurrency` in the
existing Outcome Contract (not another manifest). See the [concurrency contract definition](docs/OUTCOME-CONTRACTS-PROPOSAL.md#significant-asynchronous-operation-invariants).
The admission validator requires lifecycle and typed identity/metadata declarations, actual-use
validation, atomic conditional publication where applicable, explicit applicability of boundary
roles, independent race clauses with verified native positive and negative controls, and a
replay/recovery clause. The existing contract lock and leaf fingerprints include these rules.
A change to the approved declaration requires renewed approval. A synchronous operation does not
need this section. Static declaration admission is not proof of runtime correctness: the controller
must discover and review the actual boundary inventory and ensure the approved native tests pause,
mutate and resume the real persistence path, and verify the resulting state. The native evidence
verifier rejects missing control, wrong candidate or a counterexample accepted by the oracle.

### Resource-intensive operations

Classify resource-intensive operations independently in the protected inventory's
`resource_intensive_operations` (and separately list cancellable members in
`cancellable_resource_operations`). Each must have `significance: [resource-intensive, ...]`
and a `resources` section in its Outcome Contract. Both inventory lists are required when
resource contracts are present, including an explicit empty cancellation list when appropriate.
Observed workload sizes, project-owned ceilings and growth bounds, admission capacity,
unrelated-operation responsiveness and cancellation resource lifetime each have exact native
positive/negative proofs. See the [resource contract schema and review requirements](docs/OUTCOME-CONTRACTS-PROPOSAL.md#resource-intensive-operation-safety).
The reviewed budget document is itself a proof-definition input; changing a limit
invalidates the approval and native receipt fingerprints. There is no universal memory,
CPU, elapsed-time or concurrency threshold, nor a new testing language.

### Exact native tests and protected receipts

`delivery_assurance_outcome_native` adds one concrete `native-test-v1` adapter for
an exact pytest test/case representing **one approved assertion boundary**.
The positive and negative controls use the same test function and approved
oracle files, with distinct case selectors. For this single-assertion adapter,
verify prerequisite technical success and target identity in test setup before the
semantic assertion; a setup error does not qualify as a counterexample. `run_pytest_case` runs a native pytest
reporting hook in an already isolated worker; `issue_native_receipt` checks exact
setup/call/teardown, successful execution or assertion failure, observed input
identity, approved oracle digest, and writes a write-once receipt and native
log/report artifacts to the controller-owned store. An unrelated exception,
setup failure, skipped/xfail, no test, wrong case or timeout is not semantic proof.
The optional `native-test-result-v1` capability uses `verify_native_capability`
to independently recheck the scoped artifact report.

The deployment controller must establish the actual `ExecutionInputs` from its
trusted runner identity, immutable candidate components, environment and input
manifest (not copied from expected values), and prevent candidate execution from
writing the protected receipt store. `run_pytest_case` alone does not sandbox or
authenticate the worker; local tests prove the framework/reporting boundary, not
production CI authority. Multi-assertion observations, external state and human
adjudication require separately approved native capability adapters. No arbitrary
report JSON is promoted to evidence by a candidate CLI. `ProtectedFileEvidence`
validates scoped issuer, input digest, freshness, artifact hashes and registered
capability observations. The controller can use `verify_phase`, `complete`, and
`leaf_validator` for standard TSF scoring. The integration test runs real native
pytest positive/negative cases and detects a wrongly accepted counterexample;
the graph test runs the generated leaf through the real TruDag gate.

### Generated graphs

`outcomes publish` takes protected admission inputs and a controller-selected
`--owner`, `--workspace`, `--policy` and `--decision`. It publishes missing owner
leaves in an existing **protected staging graph**, registers native TruDag items,
links local criterion claims, validates links and runs `trudag manage lint
--fail-on-error` before updating policy. It refuses changes to existing protected
fingerprints, stale items, retirement and missing parents; changed meanings and
retirement require separate review. It does not commit/push or replace human
approval, and the stage must be discarded or repaired after a failed command.
`check_graph` verifies generated files/policy against compilation. Existing criteria
and unrelated decision policy entries are preserved.

Production enrollment still requires actual controller authorization, protected
execution/storage, authoritative inventory, approved semantic findings resolution,
qualified observation capabilities and review of generated graph changes. This
feature is opt-in; it never automatically claims product compliance or replaces
existing checks.
