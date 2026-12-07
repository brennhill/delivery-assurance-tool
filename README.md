# Delivery Assurance Tool

Delivery Assurance lets you require evidence that your software meets specific guarantees before you merge or roll it out. For example, if a CSV importer must leave the database unchanged when it rejects a row, you can require a check of that behavior for the exact build you plan to ship.

- **Your team supplies the guarantees, checks, and policy.** Decide what the software must do, provide a check and a trusted validator that can evaluate its evidence, and specify which evaluations each delivery decision requires. A check can come from an existing integration test, a model checker, or a formal verifier.
- **TruDAG organizes and runs the evaluations.** It uses the Eclipse Trustable Software Framework to link claims to supporting evidence, lint the graph, and score evaluations using your validators. [Eclipse TSF architecture](https://pages.eclipse.dev/eclipse/tsf/tsf/model/architecture.html)
- **Delivery Assurance enforces the policy.** The `delivery-assurance` package runs TruDAG and requires a direct score and a completed validator result for every required evaluation. The result must match the expected candidate, evaluation definition, and environment. This lets your CI block delivery when required evidence is missing, stale, or shows that a guarantee failed.

| Exit | Meaning |
| --- | --- |
| 0 | Every required evaluation passed. Both output streams are empty. |
| 1 | At least one required evaluation recorded a verified contradiction. |
| 2 | The decision is incomplete. Examples include a tool error, invalid policy, missing or duplicate entries, stale evidence, or a skipped evaluation. |

Once both tool commands succeed and their output can be read, a verified contradiction takes precedence over incomplete evaluations. The gate reports both. A strict lint failure or unusable tool output blocks scoring or interpretation and returns 2. CI should block on either nonzero status.

## Start here

You do not need every feature on day one. Adopt the tool in steps. Each step stands on its own and makes the next one cheaper.

| Step | You get | Commands | Time |
| --- | --- | --- | --- |
| 1. See it work | A passing and a failing gate on a synthetic graph | `examples/demo.py` | 5 minutes |
| 2. Name your guarantees | Every success criterion has a stable ID and a linked test | `criteria` | 1 hour |
| 3. Gate one guarantee | CI blocks a merge when that test's evidence is missing, stale, or failing | `init`, `criteria --from-test`, `pytest-evidence`, `doctor`, gate | half a day |
| 4. Keep evidence honest | Fingerprints follow their inputs, and loosening the policy needs a recorded approval | `fingerprints`, `policy-diff` | 1 hour |
| 5. Prove the checks can fail | Each required test must catch declared faults | `pytest-evidence sensitivity`, `--sensitivity-receipts` | per guarantee |
| 6. Scale out | Per-system graphs, affected-only runs, coverage gaps, signed evidence | `systems`, `require_coverage`, `signing` | as needed |

### Walkthrough: your first gated guarantee

This walkthrough follows one guarantee from a requirement to a blocking CI job. It uses a CSV importer that must leave the database unchanged when it rejects a row. The [importer example](examples/importer) contains a complete version you can run.

1. **Install** the tool and `trudag` as described in [Install](#install). Run `python3 examples/demo.py "$(mktemp -d)/pass"` from a source checkout and confirm that it exits 0 with no output. Then scaffold the files the later steps use:

   ```sh
   delivery-assurance init --root .   # writes assurance/policy.json, inputs.json and criteria.json
   ```

   `init` writes a version 1 policy whose `merge` decision lists no evaluations yet, an empty inputs manifest, and the default criteria discovery settings. It refuses to overwrite an existing file and exits 2 naming it. It prints the remaining commands with your paths filled in, using the workspace assurance/tsf; set WORKSPACE=assurance/tsf to follow the commands below. Use `--dir` for another directory, `--decision` for another decision name, and `--system NAME --paths PREFIX...` to also write a one-system plan.json for `systems`. The gate refuses a decision with no evaluations, so the policy blocks until step 4 adds the first entry.

2. **Write the guarantee as a success criterion** in a requirement document in your repository, for example docs/goals/importer.md:

   ```markdown
   ## Success criteria

   - **[importer.SC1]** A rejected row leaves the database unchanged.
   ```

3. **Link a test that proves it**, then scan. The scan exits 1 until every active criterion has a test.

   ```python
   @pytest.mark.criterion("importer.SC1")
   def test_rollback(): ...
   ```

   ```sh
   delivery-assurance criteria --root . --write-lock   # records criterion digests in criteria.lock.json
   delivery-assurance criteria --root .                # run in CI and in a commit hook
   ```

4. **Register the evaluation** in a TruDAG workspace, a separate Git repository that holds the assurance graph. The command prints a policy entry. Review it and add it to your protected `policy.json` under the `merge` decision (the one `init` wrote). Then commit the workspace, because `trudag score` reads committed items.

   ```sh
   mkdir -p "$WORKSPACE" && (cd "$WORKSPACE" && git init -q && trudag init)
   delivery-assurance criteria --root . --emit-tsf "$WORKSPACE" \
     --from-test importer.SC1 tests/test_importer.py::test_rollback --decision merge
   (cd "$WORKSPACE" && git add -A && git commit -qm "Register importer.SC1")
   ```

   Install Delivery Assurance into the same environment as `trudag`, so TruDAG can find the built-in `pytest_evidence` validator.

5. **Approve the test harness** once, in the protected verification environment. `init` prints the runner digest, which the gate checks. List only the test files, fixtures and helpers this guarantee uses. A broad `--harness tests` means any edit under `tests/` requires a new approval.

   ```sh
   RUNNER_DIGEST="$(delivery-assurance pytest-evidence init --root . --output assurance/runner.json \
     --config pytest.ini --harness tests/test_importer.py)"
   ```

   Add a `--harness` for each conftest.py, fixture file and helper the test uses. The producer refuses a test whose conftest.py is not approved.

   The runner file records absolute interpreter and configuration paths. Create it in the environment where CI runs the producer.

6. **Check the setup, then produce evidence and gate it.** Before the first gate run, `doctor` checks that `trudag` runs and can load this tool's validator, that the workspace is a committed TruDAG graph with an item for each required evaluation, and that the policy, evidence environment, fingerprints and runner are usable. It changes nothing, prints `ok` or `problem ... Fix: ...` per check, and exits 2 on any problem.

   ```sh
   delivery-assurance doctor --workspace "$WORKSPACE" --policy assurance/policy.json --decision merge \
     --inputs assurance/inputs.json --runner assurance/runner.json --runner-digest "$RUNNER_DIGEST"
   ```

   The gate itself is the CI job. Evidence binds to the exact artifact, environment, runner, and test. The candidate is the artifact's digest in `sha256:<hex>` form.

   ```sh
   ARTIFACT_DIGEST="sha256:$(shasum -a 256 "$ARTIFACT" | cut -d' ' -f1)"
   delivery-assurance pytest-evidence \
     --root . --runner assurance/runner.json --artifact "$ARTIFACT" \
     --candidate "$ARTIFACT_DIGEST" --environment "$ENVIRONMENT" \
     --criterion importer.SC1 --test tests/test_importer.py::test_rollback \
     --output "$EVIDENCE" || exit $?
   export DELIVERY_ASSURANCE_PYTEST_EVIDENCE_DIR="$EVIDENCE"
   delivery-assurance --workspace "$WORKSPACE" --policy assurance/policy.json --decision merge \
     --candidate "$ARTIFACT_DIGEST" --environment "$ENVIRONMENT" \
     --runner-digest "$RUNNER_DIGEST" --log-dir "$LOGS"
   ```

   Use a fresh `$EVIDENCE` directory for each pipeline run. Run the producer once per gated test into the same directory. The validator picks the single run that holds each evaluation, and refuses a directory with two runs for one evaluation.

7. **Watch it block.** Break the rollback and rerun: the gate exits 1 and names `CRITEVAL-IMPORTER_SC1`. Skip the test or edit it without refreshing the policy, and the gate exits 2. Open `$LOGS/run-*/summary.md` to see what the decision rested on.

8. **Lock it in.** Add these to CI:
   - `criteria --emit-tsf "$WORKSPACE" --policy assurance/policy.json`, so editing a criterion or its linked tests changes the generated fingerprint and old evidence goes stale. This refreshes `criterion_evidence` entries only. An evaluation registered with `--from-test` keeps its policy entry until you run `refresh` for that criterion (see the next section). Use `fingerprints --inputs` for hand-written evaluations.
   - `policy-diff --base`, so removing the guarantee or narrowing its harness needs a recorded approval.

   Then declare a fault the test must catch. See [Prove that a required check can fail](#prove-that-a-required-check-can-fail).

### When a gated test changes

Editing a gated test is meant to invalidate its evidence. `refresh` runs the review steps for one criterion:

```sh
delivery-assurance refresh importer.SC1 --root . --workspace "$WORKSPACE" \
  --policy assurance/policy.json --decision merge --runner assurance/runner.json
```

It re-emits the claim and evaluation exactly as step 4's `criteria --emit-tsf ... --from-test` does. It uses the criterion's only linked test, or the node given with `--test` when several tests are linked. Then it prints a reviewable plan on stdout:

- `trudag manage set-item <ITEM>` for each item it created or changed, and `trudag manage set-link <PARENT> <CHILD>` for their link. Run them in the workspace after review, then commit the workspace.
- The evaluation's policy fingerprint, old and new. The policy is unchanged until you rerun with `--write`, which updates only that entry and replaces the file atomically. Version 1 policies only.
- With `--runner`, whether the test is an approved harness input and whether the harness digest changed. If either needs action, review the edit, delete `assurance/runner.json`, re-run `pytest-evidence init`, and give CI the new runner digest.

Pass `--config` when the criteria generator used custom discovery settings, and `--trudag` for a pinned executable. `refresh` exits 0 when nothing changed, 1 when something needs review, and 2 on an error such as an ambiguous link, a missing graph or an unusable policy or runner. Then produce fresh evidence and sensitivity receipts.

`policy-diff` reports the digest updates as refreshes, which need no approval.

Coding assistants can guide this flow interactively. See [Onboard with agent skills](#onboard-with-agent-skills).

### Commands at a glance

| Command | Purpose | Exit 1 means | Exit 2 means |
| --- | --- | --- | --- |
| `delivery-assurance init` | Write a starting policy, inputs manifest, criteria settings and optional system plan | — | a file exists or could not be written |
| `delivery-assurance doctor` | Check trudag, its validator plugin, the workspace, policy and environment before the first gate run | — | a check found a problem |
| `delivery-assurance` | Gate one decision on one TSF graph | a required guarantee was contradicted | evidence is missing, stale, skipped, unsigned, or the input is unusable |
| `delivery-assurance systems` | Gate selected, affected, or all systems | as above, in any selected system | as above, plus uncovered changes when the plan requires coverage |
| `delivery-assurance criteria` | Check that criteria have IDs, tests, and passing results | findings | invalid configuration |
| `delivery-assurance pytest-evidence` | Run one approved test and write candidate-bound evidence | — | the evidence could not be produced |
| `delivery-assurance pytest-evidence --all` | Write evidence for every pytest evaluation a decision requires | — | an evaluation could not be mapped or produced, or the decision requires none |
| `delivery-assurance pytest-evidence init` | Write and digest the approved runner specification | — | probe or write failed |
| `delivery-assurance pytest-evidence sensitivity` | Run a required test under each declared fault and, with `--generate`, each generated mutant | a fault went undetected or mutants survived below the kill ratio | receipts could not be produced or a run was incomplete |
| `delivery-assurance evidence run` | Run one test command of any stack and write candidate-bound evidence | — | the evidence could not be produced |
| `delivery-assurance tlc` | Run a trusted bounded TLA+ model with the pinned TLC 1.8.0 JAR | TLC found a violation | the JAR digest did not match, or TLC failed or timed out |
| `delivery-assurance refresh` | Re-emit one criterion's evaluation after its test changed and print what needs review | items, the policy entry or the runner need review | ambiguous link, missing graph, or unusable policy or runner |
| `delivery-assurance fingerprints` | Check or refresh policy digests from declared inputs | a digest is stale | invalid manifest |
| `delivery-assurance policy-diff` | Require approval for weakening policy changes | an unapproved weakening or an invalid approval | unusable input, or signed approvals without the verifier |
| `delivery-assurance verify-decision` | Verify a signed gate decision for a candidate | the signed decision did not pass | the bundle, signer, statement, candidate, or decision cannot be verified |
| `delivery-assurance outcomes` | Plan, lock, admit, select, compile or publish owner-local Outcome Contracts (`plan`, `jobs`, `compile`, `admit`, `lock`, `affected`, `publish`) | — | a declaration, admission, selection or publication check failed |

Every command accepts `--help`.

## Install

The wrapper supports Python 3.11+. Its one runtime Python dependency is PyYAML, which `delivery-assurance outcomes` uses to read strict YAML declarations; other commands do not import it. Install it from the versioned Git release. Install the `trudag` CLI separately. The integration test uses Eclipse TSF tag `v2026.01.28-01` (`trustable` version `2026.1.28.post1`), tested with Python 3.12.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install 'git+https://github.com/brennhill/delivery-assurance-tool.git@v0.6.0'
python -m pip install 'git+https://gitlab.eclipse.org/eclipse/tsf/tsf.git@d77dcb1953b568445ca246d2932c073b0b70f934'
```

From a source checkout, `python3 -m delivery_assurance --help` also works. Use `--trudag /absolute/path/to/trudag` if the trusted executable is outside your `PATH`. Pin the gate and TSF revisions in CI and validate upgrades against your graph.

### Upgrading from 0.5

Outcome contracts move to version 2, and version 1 contracts are refused. Add `surfaces`,
`conditions` and `relations` to each contract, and give each clause a `surface` or `relation`
and its `conditions`. See [Surfaces, conditions and relations](#surfaces-conditions-and-relations).

### Upgrading from 0.4

0.5.0 replaces the flat top-level modules with one `delivery_assurance` package. The `delivery-assurance` command and its existing subcommands and flags are unchanged. Code that imports the tool must change:

| 0.4 import | 0.5 import |
| --- | --- |
| delivery_assurance_criteria.criterion_fingerprint | `delivery_assurance.traceability.criterion.criterion_service.criterion_fingerprint` |
| delivery_assurance_criteria.check_result | `delivery_assurance.traceability.criterion.criterion_service.check_result` |
| delivery_assurance_outcomes and the other outcome modules | the `outcomes` context; see [Where the controller API lives](#where-the-controller-api-lives) |
| pytest -p delivery_assurance_native_pytest | `-p delivery_assurance.outcomes.native_receipt.gateways.native_pytest_observer` |

Records written by earlier versions are not accepted:

- Pytest evidence records now list every run (`runs`, `run_count`). Produce fresh evidence; the validator refuses records without them.
- A sensitivity receipt for a patch fault must record `patched_files`. Rerun `pytest-evidence sensitivity` so the gate does not treat old receipts as stale.

## Onboard with agent skills

Install the [Agent Skills](https://agentskills.io/specification) from your application repository. The skills installer prompts for the target coding assistant. [Skills installer documentation](https://github.com/vercel-labs/skills#install-a-skill)

```sh
npx skills add brennhill/delivery-assurance-tool
```

For manual installation, copy the desired skill directories, including their companion skills, into your assistant's project skills directory.

1. Invoke [`map-subsystems`](skills/map-subsystems/SKILL.md) at the application root or name a subsystem, such as Jobs. Confirm its immediate children and iterate down that branch. The shared system plan retains dependencies to consumers in other branches.
2. Invoke [`onboard-subsystem-assurance`](skills/onboard-subsystem-assurance/SKILL.md) for one mapped subsystem, such as Job Recovery. The owner works through a concrete failure scenario before the agent proposes a guarantee. The skill then guides the first executable claim and checks that a contradiction and stale evidence both block the gate.

The CLI and `trudag` use the [same install steps](#install). Begin with one locally runnable subsystem. Affected and full-application decisions require completed setup for every selected subsystem. Use your protected review workflow for decisions that change a guarantee or its required evidence.

## Bounded TLA+ evaluations

For concurrency, retry ordering and recovery guarantees, use the
[creation skill](skills/create-formal-verification/SKILL.md) and
[maintenance skill](skills/maintain-formal-verification/SKILL.md). Keep a real entry-point
evaluation alongside the model.

Provision Java 21 and the [pinned TLC 1.8.0 JAR](https://github.com/tlaplus/tlaplus/releases/tag/v1.8.0)
in the protected evaluation environment. Run only trusted models there.

```sh
delivery-assurance tlc --model proof/Cascade.tla --config proof/Cascade.cfg \
  --jar /opt/assurance/tla2tools.jar --log-dir .assurance/tlc --timeout 60
```

The runner verifies the JAR digest, saves the complete TLC log and reports exit 0 for a completed
check, 1 for a violation and 2 for incomplete execution. Have the protected validator bind that
result and log to the candidate, environment, model, configuration, imported modules and tool
inputs before invoking the decision gate. Review the model-to-code mapping when those operations
change. A passing model covers only its documented bounds and assumptions.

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

The gate runs `trudag manage lint --fail-on-error` followed by `trudag score --validate --dump PATH` in the TSF checkout. Set `--timeout` to change the 300-second limit per command, and `--deadline` to bound the whole run across every subprocess. A run that reaches either limit stops the tool's process group and is incomplete. Each run gets a fresh log directory containing the full merged stdout and stderr for each attempted command, the score dump, any validator results, and a reviewer summary. summary.md and summary.json list every required evaluation, including passes, with its result, evidence pointer, fingerprint, and (for version 2) its property and verification scope. They give an approver the evidence a decision rested on. A systems run also writes a top-level summary with the selection reason, each system's results, and any coverage gaps. The gate reports only actionable failures to stderr, sorted by stable evaluation ID. Decision-wide failures use `@gate`. Where available, diagnostics include evidence and log locations.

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

`--system` selects the named contexts and includes producers required by cross-system assumptions. Affected mode adds transitively downstream contexts before running the selected graphs. A partial pass provides evidence for the selected systems. Use `--all` when the decision requires a fresh application-wide check. Each invocation uses one expected candidate and environment for its selected systems. Use separate CI invocations when evidence is scoped to different environments. Selection and full tool logs are saved under `--log-dir`. On the terminal only failures appear, sorted by system and evaluation ID, with the same exit codes as the single-graph command. A verified contradiction takes precedence over incomplete evidence across selected systems. The cost of scoring depends on the selected graphs. Unselected graphs launch no `trudag` commands.

Affected mode also writes coverage.json to the run directory. It records changed paths that no system owns and, for systems whose plan entry names an inputs manifest (`"inputs": "graphs/billing/inputs.json"`), changed paths outside the declared inputs of every evaluation that the system's decision requires. Systems without a manifest are listed as `unassessed`. By default the report leaves the decision and the silent terminal output unchanged. Set `"require_coverage": true` at the top level of the trusted plan to make each gap an incomplete finding. The [inputs manifest](#derive-fingerprints-from-declared-inputs) is the same file that keeps fingerprints current.

A consumer can declare an assumption such as `system:billing/charge-atomicity@1` in its version 2 policy. The producer must be a declared dependency and its selected policy must require an evaluation whose `property` is exactly `charge-atomicity@1`. The systems gate verifies the producer and its required assumptions for the same candidate and environment, even when only the consumer was selected. A producer change uses the usual downstream selection. Use the systems gate for policies with cross-system assumptions.

## Policy and validator results

The [example policy](examples/policy.json) has integer `version` 1 and a `decisions` object. Each decision maps an explicit, nonempty set of evaluation IDs to trusted fingerprints in the form `sha256:<64 lowercase hex digits>`. Use normative leaf statements with direct validators. Derive each fingerprint from the inputs that define that evaluation, including its check implementation and relevant configuration or fixtures. Change the fingerprint when those inputs change, even if the statement ID stays the same. Declare those inputs so the fingerprint follows them automatically, as described in [Derive fingerprints from declared inputs](#derive-fingerprints-from-declared-inputs).

A version 2 policy uses the same decision and evaluation IDs. Each evaluation value is an obligation with these required fields.

| Field | Value |
| --- | --- |
| `property` | Immutable reference to the versioned guarantee |
| `assumptions` | Ordered list of versioned assumptions, which may be empty |
| `subject` | Immutable reference to the model, interface, or implementation scope |
| `verifier` | Immutable reference to the approved verifier version |
| `configuration` | SHA-256 digest of the verifier configuration |
| `evaluation` | SHA-256 digest of the underlying evaluation inputs |

An optional `verification` object requires the validator to report the same evidence kind and scope.

| Kind | Scope fields |
| --- | --- |
| `test` | `test` holds the exact test ID. |
| `bounded-model` | `bounds` maps bound names to nonnegative integers. |
| `implementation-proof` | `obligations` names the required proof obligations and `assumptions` lists the assumptions the verifier may accept. |

A bounded-model pass means the validator completed exploration within those bounds. A proof pass means all named obligations were discharged under the declared assumptions. A verified counterexample is a contradiction. Timeouts, unknown results, and undischarged obligations are incomplete. An exhaustive [lease model example](examples/lease_model.py) tests the bounded-model path and produces a counterexample when the model allows expired workers to commit.

Use `delivery_assurance.gating.policy.policy_domain.obligation_fingerprint(evaluation_id, observed_definition)` in a trusted validator to produce the result fingerprint once it has verified the observed definition. The fingerprint covers the whole obligation and its evaluation ID. Editing any field makes a result for the previous definition stale. Candidate and environment are still checked separately. Criteria generation can write TSF files for either version. Its optional `--policy` refresh supports version 1 policies.

### Derive fingerprints from declared inputs

A fingerprint maintained by hand can go stale silently. A check changes, nobody updates the policy, and the gate keeps accepting evidence for the old check. To prevent that, declare each evaluation's inputs in an inputs manifest next to the policy.

```json
{
  "version": 1,
  "root": "..",
  "evaluations": {
    "EVAL-001": {"fingerprint": ["checks/readiness.py", "fixtures/readiness"]},
    "OBL-001": {"evaluation": ["tests/test_lease.py"], "configuration": ["pytest.ini"]}
  }
}
```

Paths are files or directories relative to `root`, which is itself relative to the manifest. A version 1 entry's fingerprint is the digest of its `fingerprint` inputs. A version 2 obligation takes its `evaluation` and `configuration` digests from inputs of the same names. Its obligation fingerprint, and therefore any earlier evidence, changes with them.

```sh
delivery-assurance fingerprints --policy policy.json --inputs policy.inputs.json          # check
delivery-assurance fingerprints --policy policy.json --inputs policy.inputs.json --write  # refresh
```

The check exits 1 when a policy digest disagrees with its declared inputs or a declaration matches no required evaluation. It exits 2 for an invalid manifest or input. Evaluations without declared inputs are listed as notes. Run the check in CI so an input edit cannot merge without a policy update through your protected review. A trusted validator recomputes the same digest from the observed inputs with `delivery_assurance.platform.digests.input_digest(root, paths)`.

### Prove that a required check can fail

A test that cannot fail proves nothing. A policy can declare faults that each required check must catch. A fault is either a patch applied to a disposable copy of the approved checkout, or a fixture environment setting:

```json
"sensitivity": {
  "CRITEVAL-IMPORTER_SC1": {
    "level": "required",
    "faults": [
      {"id": "drop-rollback", "patch": "faults/drop-rollback.patch"},
      {"id": "clock-skew", "fixture": {"env": {"APP_CLOCK_SKEW": "30"}}}
    ]
  }
}
```

The level defaults to `required`. Patch paths are relative to the policy. Produce receipts with the protected runner:

```sh
delivery-assurance pytest-evidence sensitivity --root "$APPROVED_CHECKOUT" \
  --runner assurance/runner.json --policy assurance/policy.json --decision merge \
  --evaluation CRITEVAL-IMPORTER_SC1 --test 'tests/test_importer.py::test_importer' \
  --artifact dist/app.whl --output "$PROTECTED/sensitivity"
```

The test must be inside the runner's approved harness, and it must pass without any fault before faults are run. Each receipt records its test, and the gate accepts it only for the test that the validator result reports. The command exits 1 when a fault goes undetected and 2 when a fault run is incomplete. Every fault named under `sensitivity` must be required by some decision. Only a completed assertion failure counts as detection. A pass is recorded as undetected. A patch that no longer applies, a patch that touches the approved harness, or a run that does not complete is recorded as incomplete. Each receipt is keyed on the evaluation's policy fingerprint and a digest of the fault, including the patch bytes. The run is reused until the check, its declared inputs, or the fault changes, so it does not need to repeat on every merge.

A patch fault's receipt also records `patched_files`: the SHA-256 of every file the patch modifies, read from the approved checkout before patching. Paths come from the patch's `---` and `+++` headers and must be normalized repository-relative paths. A header with an absolute path, `..`, or a quoted name makes the fault incomplete. A file the patch creates has no digest. The gate recomputes the digests, so editing or deleting a patched file makes the receipt stale until sensitivity runs again. A receipt for a patch fault without matching `patched_files` is stale too. Fixture faults have no patched files.

#### Generated mutants

Hand-written faults show that a check catches the breakages someone thought of. An evaluation can also require its check to kill a share of mutants generated from the source:

```json
"sensitivity": {
  "CRITEVAL-IMPORTER_SC1": {
    "generate": {"paths": ["src/importer.py"], "min_kill_ratio": 0.8, "max_mutants": 50}
  }
}
```

`paths` lists repository-relative Python source files, each ending in .py. `min_kill_ratio` must be above 0 and at most 1. `max_mutants` ranges from 1 to 500 and defaults to 50. An entry can declare `faults`, `generate`, or both. Pass `--generate` to the sensitivity command to run the mutants as well as the declared faults:

```sh
delivery-assurance pytest-evidence sensitivity --root "$APPROVED_CHECKOUT" \
  --runner assurance/runner.json --policy assurance/policy.json --decision merge \
  --evaluation CRITEVAL-IMPORTER_SC1 --test 'tests/test_importer.py::test_importer' \
  --artifact dist/app.whl --output "$PROTECTED/sensitivity" --generate
```

The generator uses the Python standard library. It applies these operators: flip a comparison (`==`/`!=`, `<`/`>=`, `>`/`<=`), swap `and` and `or`, remove `not`, flip `True` and `False`, add 1 to an integer constant, and return `None` instead of a value. Each mutant changes one span of one file and leaves the rest of the file unchanged. Mutants are ordered by path, line, column and operator. Only the first `max_mutants` are used. Each mutant ID is a digest of its path, operator, location and replacement, so the same source always yields the same IDs. Each mutant is written over its file in a disposable copy of the checkout, and the test runs as it does for a fault. The command writes one receipt per mutant in the evaluation's .generated directory and a summary next to it in .generated.json. The summary records the kill ratio, the digest of each subject file, and the survivors as `path:line operator`. Only a detected mutant counts as killed, so an incomplete mutant lowers the ratio. The command exits 1 when the ratio is below the minimum and a mutant survived. It exits 2 when the ratio is below the minimum only because of incomplete runs, when a subject is not valid Python, or when the paths yield no mutants.

The gate regenerates the mutants from the current files and requires the summary to list exactly that set. It also requires the subject digests to match, and every mutant log to match its digest. The summary's kill ratio must reach `min_kill_ratio`; a ratio exactly at the minimum passes. Otherwise the evaluation is incomplete (exit 2), and the message lists the survivors. The reviewer summary reports generated mutants under the key `@generated`.

#### Gate the receipts

Pass `--sensitivity-receipts "$PROTECTED/sensitivity"` to the gate. For `systems`, pass a directory with one subdirectory per system. A missing, stale, tampered, or undetected receipt for a `required` evaluation makes the decision incomplete (exit 2). An `advisory` gap appears only in the reviewer summary. The gate reads patched files and mutant subjects from the Git checkout that contains the policy file. It finds that checkout by looking for `.git` in the policy's directory and its parents. Pass `--source-root DIR` to the gate or to `systems` to use another checkout. When no checkout is found, patch faults and generated mutants are incomplete.

For `policy-diff`, these changes are weakening: lowering a level, removing a fault, removing `generate`, removing one of its paths, or lowering `min_kill_ratio` or `max_mutants`. The reverse changes are strengthening.

### Require signed evidence

The gate trusts evidence records in a protected directory. To also authenticate who produced them, require a Sigstore signature from your CI identity:

```json
"signing": {
  "identity": "https://ci.example.com/org/app/workflows/assurance@refs/heads/main",
  "issuer": "https://token.actions.githubusercontent.com"
}
```

Install the optional verifier with `pip install 'delivery-assurance-tool[sigstore]'`. Without the extra, the install adds only PyYAML. Sign each evidence record in CI, writing the bundle beside it as `<record>.sigstore.json`:

```sh
sigstore sign --bundle "$RECORD.sigstore.json" "$RECORD"
# or, as an in-toto attestation whose subject is the record:
sigstore attest --predicate predicate.json --predicate-type https://example.com/delivery-assurance/v1 \
  --bundle "$RECORD.sigstore.json" "$RECORD"
```

When the policy declares `signing`, each passing evaluation is incomplete (exit 2) if any of these hold:

- its evidence pointer is not a local file;
- the bundle is missing;
- the verifier is not installed;
- the certificate identity or issuer differs;
- the signature or transparency-log entry does not verify;
- an attestation does not name the record's SHA-256 digest as a subject;
- the signed record's `id`, `candidate`, `fingerprint`, `environment` or `outcome` differs from the validator result;
- a detected sensitivity receipt has no verified bundle beside it.

Verification uses the Sigstore public-good trust root. Adding `signing` is a strengthening change for `policy-diff`. Removing it or changing the identity is a weakening change.

### Sign and verify the decision

Each gate and `systems` run writes decision.intoto.json beside summary.json in its run directory. It is an in-toto Statement v1 with predicate type `urn:delivery-assurance:decision:v1`. The predicate records the `decision`, `candidate`, `exit_status`, `tool_version`, `policy_digest`, `environment`, and each evaluation's `id`, `status` and `fingerprint`. A `systems` statement uses the plan's digest as `policy_digest`, prefixes each evaluation with its system, and adds each system's policy digest under `policies`. The statement has no timestamps, so the same decision on the same inputs produces the same bytes. When the candidate is a `sha256:<hex>` digest, the subject is `{"name": "candidate", "digest": {"sha256": "<hex>"}}`. Otherwise the subject is the digest of summary.json.

Add `--sign-decision` to the gate or `systems` to sign the statement in CI with Sigstore keyless signing. The signature uses the job's ambient OIDC identity, for example GitHub Actions with `id-token: write`, and needs the `sigstore` extra. The DSSE bundle is written as decision.intoto.json.sigstore.json. If the extra is missing, no credential is found, or signing fails, the decision is incomplete (exit 2), even when every evaluation passed.

A later stage, such as promotion, checks the signed decision before it trusts it:

```sh
delivery-assurance verify-decision --statement "$RUN/decision.intoto.json" \
  --bundle "$RUN/decision.intoto.json.sigstore.json" \
  --identity "https://github.com/org/app/.github/workflows/assurance.yml@refs/heads/main" \
  --issuer https://token.actions.githubusercontent.com \
  --candidate "$ARTIFACT" --decision merge
```

The command exits 0 when the bundle is a valid signature from that identity over exactly the statement file, the statement covers `--candidate` (and `--decision` when given), and its `exit_status` is 0. It exits 1 for a verified statement of a failing or incomplete decision. Any signature, identity, statement, candidate, or decision mismatch exits 2.

### Review weakening policy changes

Removing a required evaluation makes the gate easier to pass, and so does loosening its scope. `policy-diff` classifies every change against a baseline:

- **Strengthening:** adding a decision, an evaluation, a bound, a proof obligation, or a fault, or raising sensitivity or an evaluation's `runs`.
- **Refresh:** only digests changed.
- **Weakening:** any other change, including a shape the tool does not recognize. Examples: removing a decision or evaluation, narrowing a bound, dropping an obligation, accepting an assumption, changing a test, verifier, property, or subject reference, or lowering sensitivity or an evaluation's `runs`.

Each weakening change needs an approval in the policy's top-level `approvals` list. An approval quotes the exact change string the tool prints, so it cannot cover any other change. Its record is a URL or a file relative to the policy, as with criteria decisions. The gate ignores `approvals`.

```json
"approvals": [
  {"change": "remove merge/EVAL-002", "approver": "Owner", "date": "2026-12-05",
   "record": "https://github.com/org/repo/pull/42"}
]
```

```sh
# CI: compare with the policy at the trusted base commit.
delivery-assurance policy-diff --policy assurance/policy.json --repo . --base "$BASE"
# Local: compare with a committed snapshot, and record it once approved.
delivery-assurance policy-diff --policy assurance/policy.json --lock assurance/policy.lock.json --write-lock
```

Add `--inputs`, `--plan` and `--runner` to compare those trusted files too. Each of these counts as weakening: dropping a declared input, unmapping a path, removing a system or dependency, turning off `require_coverage`, or narrowing `harness_inputs`. Runner digest updates count as refreshes. An approval counts only if it was added since the baseline, so an old approval cannot cover a repeated change.

The command exits 1 when a weakening change lacks an approval or an approval is malformed, and 2 for unusable input. Prefer the `--base` form in CI. A pull request can edit the policy and its lock together, but it cannot edit the base commit. Without `approvers`, the tool checks only the form of an approval record. Your protected review, such as CODEOWNERS on the policy files, authenticates it.

To authenticate approvals in the tool itself, declare who may sign them:

```json
"approvers": [
  {"identity": "owner@example.com", "issuer": "https://github.com/login/oauth"}
]
```

Then every approval added since the baseline must also name a `bundle`, a path relative to the policy file. The bundle holds a Sigstore signature over the approval's canonical form: the record without `bundle`, as JSON with sorted keys and compact separators. A reviewer signs it like this:

```sh
python3 -c 'import json, sys; r = json.load(sys.stdin); r.pop("bundle", None); sys.stdout.write(json.dumps(r, sort_keys=True, separators=(",", ":")))' \
  < approval.json > approval.canonical.json
sigstore sign --bundle assurance/approvals/remove-merge-EVAL-002.sigstore.json approval.canonical.json
```

Here approval.json holds the approval record. Add `"bundle": "approvals/remove-merge-EVAL-002.sigstore.json"` to the record in the policy. An unsigned approval, a missing or unverifiable bundle, or a signature from an undeclared identity counts as an invalid approval (exit 1). Without the `sigstore` extra, the command exits 2. When the baseline declares `approvers`, its list applies, so a change cannot add its own signer and approve itself. Adding `approvers` is a strengthening change. Removing or changing them is a weakening change, and its approval must be signed by an approver from the baseline. The gate ignores `approvers`.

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
@pytest.mark.criterion("notifications.SC1", "notifications.SC2")  # primary form for pytest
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

A decision goes right after the ID: `**[schema.SC6]** (decision: Brenn, 2026-11-28, https://github.com/org/repo/pull/12)`. The record is a URL or a repository file; a file must exist. A URL is checked for form only, since the scan never uses the network. A decided criterion needs no test and is counted on stderr. Add `; review: YYYY-MM-DD` inside the parentheses when the decision should be revisited.

Pending criteria expire so a temporary exemption cannot become permanent. `--write-lock` records the day each pending criterion was first locked, and the criterion expires `pending_max_days` (default 90) later. Write `(pending: <reason>; until: YYYY-MM-DD)` to set the date explicitly. A decision expires only on its `review` date. The scan lists items that expire within 14 days on stderr, then reports them as findings once the date passes. Use `--today YYYY-MM-DD` for a fixed evaluation date.

Register the pytest marker (`markers = ["criterion(id): success criterion this test proves"]`) if you run pytest with `--strict-markers`.

| Finding | Meaning |
| --- | --- |
| `missing-id` | A criterion list item has no ID. |
| `wrong-prefix` | The ID prefix is not the document's slug. |
| `duplicate-id` | Two criteria share an ID, in one document or across documents. |
| `unlinked` | No test links an active criterion. |
| `pending-without-reason` | `(pending)` without `: <reason>`. Pending criteria with a reason are listed on stderr and do not fail. |
| `unknown-id` | A test or a declared check names an ID no criterion has. |
| `link-without-test` | A link comment or docstring has no test definition after it, so no test proves anything. |
| `linked-failing`, `linked-skipped`, `linked-not-run` | With `--test-results`: a linked test failed, every linked test was skipped, or no linked test appears in the results. |
| `check-incomplete`, `check-kind`, `duplicate-check` | A check lacks one of `id`, `kind`, `command`, `lane`, `proves`; has another kind; or reuses an id. A malformed manifest exits 2. |
| `decision-incomplete`, `decision-record-missing` | A decision lacks approver, ISO date or record, or its record file does not exist. |
| `pending-expired`, `decision-review-due` | A pending criterion passed its `until` date or maximum age, or a decision passed its `review` date. Prove or decide the criterion, or record a new date. |
| `pending-unrecorded` | With a lock file, a pending criterion has no recorded start. Run `--write-lock` to start its clock. |
| `expiry-invalid` | An `until` (pending) or `review` (decision) date is malformed or uses the wrong key. |
| `unrecorded`, `changed`, `retired` | The criterion is new, its text changed under the same ID (a silent renumbering or rewording), or it was removed, compared with the committed lock file. Make the tests follow, then run `--write-lock`. |

A link alone shows that a test claims the criterion, not that it passed. Pass the run's JUnit XML with `--test-results` (repeatable) to check outcomes too. pytest writes it with `--junitxml=PATH`, and most JavaScript runners have a JUnit reporter. Python cases are matched through their `classname`. Other languages need the reporter's `file` attribute, and a test title may carry its suite names as a prefix. Parameterized cases combine. One linked failure is a finding even when another linked test passed. With `--json`, each criterion lists `test_outcomes`.

```sh
pytest --junitxml=reports/junit.xml
delivery-assurance criteria --root . --test-results reports/junit.xml
```

Exit 0 means clean, 1 means findings (printed to stderr), 2 means invalid configuration. The lock file (criteria.lock.json by default) records a digest of each criterion's text and the start day of each pending criterion; commit it with the documents. `--no-lock` turns renumbering detection off.

Configure paths with flags or a JSON file passed as `--config`, with the keys `docs`, `exclude`, `tests` (glob lists), `section`, `id_pattern` (a regex with a named group `id` and an optional group `slug`), `lock`, `evidence` and `pending_max_days`. In commit hooks, pass `--changed <paths>`: the command exits 0 at once unless a document, test or the lock changed, and otherwise scans everything.

```sh
CHANGED=$(git diff --name-only --cached)
delivery-assurance criteria --root . --config criteria.json --changed $CHANGED
```

### Emit TSF claims from criteria

`--emit-tsf DIR` writes one claim (`CRIT-<ID>.md`) and one leaf evaluation (`CRITEVAL-<ID>.md`) per active criterion into a TSF workspace. The evaluation lists the linked tests as evidence (`type: criterion_evidence`) and references their files. Its configuration carries a fingerprint over the criterion text and the linked test files; `delivery_assurance.traceability.criterion.criterion_service.criterion_fingerprint` computes the same value for your trusted validator. With `--policy FILE [--decision merge]` the command also replaces the generated `CRITEVAL-*` entries of that decision with the current fingerprints, so editing a criterion or its tests makes old evidence stale at the gate.

A criterion proved by checks gets an evaluation of type `criterion_evidence` that lists each check with its recorded-result path. Record each run where the check executes:

```sh
make check > check.log 2>&1; status=$?
delivery-assurance criteria --record-check make-check --candidate "$(git rev-parse HEAD)" --exit-code $status --log check.log
```

The record holds the check's declaration, the candidate, the exit code and the log's fingerprint. `delivery_assurance.traceability.criterion.criterion_service.check_result(root, results, check, candidate)` gives your trusted validator `pass`, `fail` or `incomplete`. An absent record, another candidate, a changed declaration or a log that no longer matches its fingerprint is `incomplete`, so stale evidence never passes. Decided and pending criteria get no evaluation.

Generated files carry `generated-by: delivery-assurance criteria` in their front matter. Only those files are rewritten or removed; a hand-written claim with the same name stops the run with exit 2. The command prints the `trudag manage add-item`, `create-link` and `remove-item` commands for new and retired items; run them in the workspace to update the graph.

### Register one evaluation from a test

In an initialized TruDAG workspace, register a single linked test and print the proposed merge policy entry.

```sh
delivery-assurance criteria --root . --emit-tsf "$WORKSPACE" \
  --from-test importer.SC1 tests/test_importer.py::test_rollback --decision merge
```

The test must already be linked to the active criterion by a supported marker. The command creates the claim and evaluation, registers both with TruDAG, and links them. Repeating the command preserves existing graph entries and links. Review the JSON printed on stdout before adding its entry to the protected policy. The generated evaluation uses the built-in pytest validator. Install Delivery Assurance into the same environment as TruDAG so it can discover the validator entry point.

### Run and validate a pytest evaluation

Install the package and pinned pytest version in the protected verification environment. Create a trusted runner JSON file with `python` and `config` paths, `pytest_version`, and the approved SHA-256 values `python_digest` and `configuration_digest`. Pin the installed runner code with `toolchain_digest`, obtained from `python -I -m delivery_assurance.evidence.test_run.gateways.pytest_worker --fingerprint` in the approved environment. Add `harness_inputs` with checkout-relative files and directories that cover the test, fixtures, plugins, and helpers. Set `harness_digest` using `delivery_assurance.evidence.test_run.test_run_service.harness_digest(root, tuple(harness_inputs))` on the approved checkout. Keep outputs outside those inputs. The producer verifies the harness before and after execution. Runner paths are resolved from the runner JSON file.

In the approved environment and checkout, `init` computes every digest and writes the runner JSON. It refuses to overwrite an existing file, and it prints the runner digest to pass to the gate as `--runner-digest`. Review the written file, then protect it with the rest of the harness.

```sh
delivery-assurance pytest-evidence init --root "$WORKSPACE" --output "$RUNNER_SPEC" \
  --config pytest.ini --harness tests --python /approved/venv/bin/python
```

```sh
DELIVERY_ASSURANCE_PYTEST_EVIDENCE_DIR="$(
  delivery-assurance pytest-evidence --root "$WORKSPACE" --runner "$RUNNER_SPEC" \
    --artifact "$ARTIFACT" --candidate "$ARTIFACT_DIGEST" --environment "$ENVIRONMENT" \
    --criterion importer.SC1 --test tests/test_importer.py::test_rollback \
    --output "$TRUSTED_EVIDENCE_DIR"
)" || exit $?
export DELIVERY_ASSURANCE_PYTEST_EVIDENCE_DIR
```

Pass the SHA-256 of the approved runner JSON to the gate with `--runner-digest`. Supply `--config` to the evidence producer when the criteria generator used custom discovery configuration. The runner passes the artifact path to the owner-approved test in `DELIVERY_ASSURANCE_TEST_ARTIFACT`. Publish the fresh directory only when the producer command succeeds. A completed assertion failure is recorded as a contradiction. A skip, deselection, launch error, timeout, or test error makes the verification incomplete. CI must also check the producer's own exit status before invoking the gate.

For a source candidate, supply `--provenance` with a protected build receipt containing the immutable `source` identity and `artifact` SHA-256. The runner matches both fields to the expected candidate and observed artifact. When the candidate identifies source, pass the expected release SHA-256 to the gate with `--artifact-digest`. When you pass `--runner-digest` or `--artifact-digest`, every required result must state the pinned field with that value. A result that omits it is incomplete. The built-in pytest validator always states both. Keep the approved test harness, runner spec, build receipt, interpreter environment, and evidence directory under the protected workflow's control. Execute untrusted artifacts outside the protected harness's process and filesystem boundary. The trust boundary below describes how to arrange those inputs.

### Produce evidence for a whole decision

`--all` replaces `--criterion` and `--test`. It reads the trusted policy and runs every pytest evaluation that the decision requires, one producer run each, into the same `--output` parent:

```sh
delivery-assurance pytest-evidence --all --policy assurance/policy.json --decision merge \
  --root "$WORKSPACE" --runner "$RUNNER_SPEC" --artifact "$ARTIFACT" \
  --candidate "$ARTIFACT_DIGEST" --environment "$ENVIRONMENT" --output "$EVIDENCE" || exit $?
export DELIVERY_ASSURANCE_PYTEST_EVIDENCE_DIR="$EVIDENCE"
```

Two kinds of entry are pytest evaluations:

- A generated `CRITEVAL-<ID>` entry in a version 1 policy runs the criterion's linked test. A criterion linked to several tests runs the one whose generated fingerprint is the policy's, as `criteria --from-test` registered it.
- A version 2 obligation with `"verification": {"kind": "test", "test": NODE}` runs `NODE`. Its record carries the obligation's ID and the fingerprint of the definition read from `--policy`. The test file must be an approved harness input. Its bytes are bound to the record through the runner's harness digest, so pass `--runner-digest` to the gate.

Other evaluations are left to their own validators. The command prints each run directory on stdout. An entry that cannot be mapped to one test, or whose run cannot be produced, is reported on stderr as `ID incomplete - reason` after the remaining evaluations run. The command exits 0 only when every selected evaluation produced evidence. It exits 2 otherwise, and when the decision requires no pytest evaluation. A completed run whose test failed still counts as produced evidence. The gate reports that failure.

### Repeat a test to expose flakiness

A test that passes only sometimes should neither pass nor fail the gate. The optional top-level `runs` key requires consecutive runs of an evaluation:

```json
"runs": {"CRITEVAL-IMPORTER_SC1": 3}
```

Each count is an integer from 1 through 20. One run is the same as no entry. Every named evaluation must be required by some decision. The key sits outside `decisions`, so it never changes a fingerprint. `--all` takes each count from the policy. For a single test, pass `--runs N`.

The record lists every run's outcome, log digest and observation digest. A single run keeps its log and observation in the run directory. Repeated runs use `run-1` through `run-N` subdirectories. The record's outcome combines the runs:

| Runs | Outcome |
| --- | --- |
| every run passed | pass |
| every run failed by assertion | fail, a verified contradiction |
| any mix, or any skipped, errored or timed-out run | incomplete, for example `flaky: 2 of 3 runs passed` |

The validator checks each run's log and observation. It recomputes the combined outcome and treats missing or inconsistent run data as incomplete. Its result carries `run_count`. The gate treats a result with fewer runs than the policy requires as stale evidence (exit 2). For `policy-diff`, lowering or removing an evaluation's runs is a weakening change, and raising them is strengthening.

### Run and validate a non-pytest evaluation

For a stack without pytest, `evidence run` runs one test command as an argument list, without a shell, and writes the same kind of candidate-bound run directory as the pytest producer.

```sh
DELIVERY_ASSURANCE_COMMAND_EVIDENCE_DIR="$(
  delivery-assurance evidence run --evaluation EVAL-CART_SC1 \
    --artifact "$ARTIFACT" --candidate "$ARTIFACT_DIGEST" --environment "$ENVIRONMENT" \
    --output "$TRUSTED_EVIDENCE_DIR" --junit reports/junit.xml --testcase "cart adds item" \
    --timeout 600 -- npx jest --ci --reporters=jest-junit
)" || exit $?
export DELIVERY_ASSURANCE_COMMAND_EVIDENCE_DIR
```

The command runs in the current directory with the artifact path in `DELIVERY_ASSURANCE_TEST_ARTIFACT`. Its output is streamed to `command.log` in the run directory. The record holds the evaluation, candidate, environment, command arguments, exit status, log digest and artifact digest. The candidate must be the artifact's digest unless `--provenance` supplies a build receipt, as for pytest. `--timeout` bounds the command and `--deadline` bounds the whole invocation.

| Observation | Outcome |
| --- | --- |
| Without `--junit`: exit 0 | pass |
| Without `--junit`: any other exit status | fail, a verified contradiction |
| With `--junit` and `--testcase`: the testcase passed | pass |
| With `--junit` and `--testcase`: the testcase failed | fail, a verified contradiction |
| The testcase was skipped, errored, is missing or matches twice, or the report is missing or unreadable | incomplete |
| The command timed out, exceeded the deadline or could not start | incomplete |

A testcase matches by its `name` attribute or by `classname.name`. The producer copies the report into the run directory and records its digest. The producer exits 0 whenever it published a record, and 2 when it could not, for example when the artifact changed during the run.

The built-in `command_evidence` validator reads the record from `DELIVERY_ASSURANCE_COMMAND_EVIDENCE_DIR`, which may name one run or the `--output` parent with exactly one run per evaluation. Declare the evaluation in its TSF item:

```yaml
evidence:
    type: command_evidence
    configuration:
        id: EVAL-CART_SC1
        command: ["npx", "jest", "--ci", "--reporters=jest-junit"]
        testcase: cart adds item
        fingerprint: sha256:<the policy fingerprint for EVAL-CART_SC1>
```

The validator refuses a record for another evaluation, command or testcase, a log or JUnit report whose digest changed, and an outcome that disagrees with the recorded exit status or testcase. It reports the configured `fingerprint`, so derive it from the check's declared inputs with `fingerprints --inputs` and keep the item and the policy in step. The record carries no runner digest, so gate command evaluations without `--runner-digest`.

### Run the importer example

Use the source checkout's dev environment and a pinned TruDAG executable with Delivery Assurance installed alongside it. Each run takes a new output directory.

```sh
uv run --locked python -m examples.importer_demo "$(mktemp -d)/pass" --trudag "$TRUDAG"
```

Use `--scenario fail` to remove rollback protection. The test observes the database after rejection and the gate exits 1. `--scenario skipped` and `--scenario stale` exercise exit 2. Each run keeps the candidate artifact, approved graph, verifier receipt, and logs in the output directory.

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

### Surfaces, conditions and relations

A version 2 contract says where each clause is observed and under which conditions it holds.
The contract declares all four surfaces, every standard condition and the relations between
surfaces. Leaving one out fails admission; to exclude one, mark it `none` with a reason and an
approval.

| Surface | Observed at |
| --- | --- |
| `visual` | The rendered UI: page structure, accessibility tree or pixels |
| `behavior` | The interface: request and response shapes, results, limits |
| `data` | Durable state read back after the operation, never the response alone |
| `side_effects` | Calls, messages and events sent to other systems |

The standard conditions are `normal`, `concurrent`, `retry`, `partial_failure`,
`dependency_failure`, `unauthorized` and `limits`. A contract can add its own conditions, each
with a description. A relation is a claim that two surfaces agree, such as the confirmation page
showing the total that was stored.

```yaml
version: 2
operation: orders.place
# owner, entrypoint, significance, boundaries, effects and scenarios as before
surfaces:
  visual: {observed_at: confirmation page}
  behavior: {observed_at: POST /orders response}
  data: {observed_at: orders table read back after the call}
  side_effects: {none: {reason: payment is a separate operation, approval: CHG-142}}
conditions:
  normal: {}
  retry: {}
  concurrent: {}
  partial_failure: {}
  unauthorized: {}
  limits: {}
  dependency_failure: {none: {reason: no outbound dependency, approval: CHG-142}}
relations:
  - {id: shown-total, between: [visual, data]}
clauses:
  - id: total-correct
    surface: data
    conditions: [normal, concurrent, retry]
    # kind, scenario, effects, expect, criteria, proofs and negative as before
  - id: confirmation-matches-stored
    relation: shown-total
    conditions: [normal]
    # ...
```

Each clause names exactly one `surface` or one `relation`, plus at least one condition.
Admission refuses:

- a surface, condition or relation that no clause covers;
- a clause that uses a surface or condition marked `none`;
- a relation between a surface marked `none` and another.

`outcomes plan` prints a `coverage` matrix for each operation. The matrix lists the clauses
covering each surface, condition and relation, and the approved reason for each `none`.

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

`delivery_assurance/outcomes/native_receipt/native_receipt_service.py` adds one concrete `native-test-v1` adapter for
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
to independently recheck the scoped artifact report. The worker loads the reporting hook as a
pytest plugin by module path: `python -m pytest -p
delivery_assurance.outcomes.native_receipt.gateways.native_pytest_observer
--outcome-native-report REPORT -q SELECTOR`, so the worker interpreter must have this package
installed.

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
`leaf_validator` for standard TSF scoring. The integration tests run real native pytest cases, independently observe durable
SQLite state, reject wrong persisted outputs and unrelated controls, and exercise
the generated leaf through the real TruDag gate.

### Authoritative predicate evidence: what a proven outcome means

An exact native test result, including its negative control, is **execution
evidence only**. It cannot prove arbitrary prose or distinguish an unrelated
assertion failure from a wrong business result. Native-only Outcome Contracts
remain usable for static planning and receipt inspection, but their semantic
verdict is `unproven` and they cannot satisfy a delivery gate.

For a semantic verdict, add an independently reviewed finite `domain` to each
clause and a `semantic` definition to each bound proof. For example:

```yaml
# clause
domain: [ordinary-order, zero-quantity]
# proof (one positive per domain case per required phase; duplicate cases rejected)
semantic:
  version: 1
  predicate: correct-result
  predicate_digest: sha256:<approved executable predicate and control-oracle closure digest>
  predicate_entrypoint: approved.oracles:correct_result
  control_entrypoint: approved.oracles:correct_result_control
  case_entrypoint: approved.oracles:ordinary_order_membership
  adapter: durable-order-observation
  adapter_digest: sha256:<approved observation adapter closure digest>
  adapter_entrypoint: approved.observations:read_order
  case: ordinary-order
  case_definition_digest: sha256:<approved case-definition closure digest>
  coverage: enumerated
  intervention: none
  control_changes: []
  readback: true
```

All cases and phases use the same atomic predicate identity and digest. Each
negative uses the same domain case, adapter and predicate, with an independently
approved distinct intervention identifier replacing `none`, and explicit
`control_changes` allowing only necessary differences in input digest, deployment,
component manifest or entity. Candidate, environment, phase, operation and case
remain constant, with distinct run identities. `readback` is an
explicitly reviewed applicability decision; set it true when the claim concerns
persisted state. Temporal, relational, absence, preservation, failure/recovery and
arbitrary application-specific properties can be expressed in normal executable
predicate code. The adapter supplies actual pre-state, post-state and arbitrary
observed facts (including event traces); no assertion DSL is introduced.

The protected operation inventory now additionally provides a **reviewed full
requirements snapshot**, not one inferred from the candidate's implementation:

```yaml
requirements:
  version: 1
  criteria: {orders.SC1: 'sha256:<criterion text digest>'}
  supersessions: {}
  claims:
    orders.SC1:
      orders.create/deliver:
        predicate: correct-result
        predicate_digest: sha256:<approved predicate closure digest>
        predicate_entrypoint: approved.oracles:correct_result
        control_entrypoint: approved.oracles:correct_result_control
        case_entrypoint: approved.oracles:ordinary_order_membership
        cases:
          ordinary-order:
            definition_digest: sha256:<case definition digest>
            coverage: enumerated
          zero-quantity:
            definition_digest: sha256:<other case definition digest>
            coverage: enumerated
```

Every known criterion digest must be accounted for and every active criterion
must have independently approved atomic claim coverage, including its exact
predicate entrypoint/version and explicit case definition digest/coverage.
`semantic_claims(admission)` generates a review preview; generation grants no
approval. An explicitly sampled population never yields a completed verdict;
for an enumerated scope, the approved membership verifier checks the actual
input/observation population and completeness. Review the semantic correspondence
independently: an ID/link alone cannot establish entailment. A supersession requires a recorded decision matching
the protected approval reference, an active replacement and a reason; expired
review decisions or unresolved/pending requirements block semantic admission.
A missing snapshot, unsupported proof or unenrolled clause is unproven rather
than true. Keep the protected snapshot independently reviewed against the real
specification; the tool can only enumerate criteria that its input inventory and
scanner know about. Preserve the existing contract lock, reviewed scope and
findings. Use the **returned** Admission from `admit` for compilation and
verification. Unadmitted compile previews are not approval; the protected
requirements digest participates in the admitted leaf fingerprint.

The protected controller must implement and version an `ObservationAuthority`
(`outcomes/authoritative_observation/authoritative_observation_service.py`):
- `read`: decode the artifacts acquired by an independently trusted observation
  adapter, not native test report files. Obtain actual execution identity,
  deployment, artifact/components, input manifest, entity, correlation, operation
  and phase from the observed environment/actual operation and verify durable
  effects through a separate readback where applicable.
- `verify_case`: verify actual case membership and observation-population completeness
  against the exact measured case definition. Return exactly true only when the
  reviewed finite case is exercised and the necessary observation is complete.
- `evaluate`: run the independently approved ordinary executable atomic predicate
  on the observed state and facts. Return exactly a boolean, optionally wrapped
  in `PredicateEvaluation` with a diagnostic explanation; errors or incomplete
  adapters remain unproven.
- `verify_control`: independently check that the paired observation exercised the
  intended target perturbation on comparable inputs/conditions. Unrelated native
  assertion failure cannot establish a valid control.

Resolve actual, immutable code, case definition and dependency closure digests,
and approve them independently of the implementation being tested. Register
`ApprovedCode(root, inputs)` for each adapter, predicate/control/membership
implementation and case definition. The tool recomputes the existing
`platform.digests.input_digest` closure hash before/after evaluation, checks callback
source wrappers belong to that closure and matches exact module-qualified
entrypoints. The controller must independently ensure loaded code, transitive
dependencies, native executables, interpreter and acquisition path really are
those approved immutable artifacts. Hashing files cannot certify arbitrary
runtime behavior or trust a candidate-produced observation by itself. Supply an
`ExecutionIdentity` in `ApprovedInput.execution` with the expected actual run,
component and deployment identities, input digest, environment, phase, operation,
entity, correlation, case/definition digest, coverage, intervention and observation boundaries. Capture
authoritative artifacts via that adapter; the controller may pass them as
`authoritative_artifacts={"observation-readback": bytes}` to
`issue_native_receipt` (names begin with `observation-`). They use the existing
content-addressed artifact and append-only receipt store, not a new evidence
channel. Register the trusted authorities in `ProtectedFileEvidence` under
`(adapter_id, predicate_id)`. The verifier validates artifact hashes, actual
identity, readback applicability, observation freshness, exact predicate/adapter
versions and the independently evaluated boolean, plus the native lifecycle.
Run IDs identify write-once receipt generations: a new approved execution must
use a new run ID, rather than overwrite an old attestation.

Verdicts are explicit: `proven` (wire status `pass`) means the independently
approved predicate held for every required case in the *approved finite scope*,
and each target-specific negative was valid and rejected; `contradicted` (`fail`)
means a valid authoritative observation contradicted the predicate or accepted its
target control; `unproven` (`incomplete`) covers missing, invalid, stale,
unsupported or incomplete evidence. Reports include executable entrypoints and versions, actual execution identity,
case coverage, observation time, receipt/artifact digest manifest, optional
predicate explanation, matched-control identity differences and diagnostic
reasons for missing/invalid observations. A valid
contradiction survives missing sibling evidence. An affected-only phase can
report proven individual clauses but never full phase completion. For full
completion, supply fresh trusted phase resolvers via `complete(..., trusted={
"merge": resolver, "pre-release": resolver})`; historical phase summaries alone
are not sufficient.

This is a deliberately narrow claim, conditional on the independently approved
oracle and trustworthy observation/acquisition path. It is **not** proof that
arbitrary natural-language requirements are semantically correct, that a finite
domain covers every possible execution, or that an unmodeled system behavior is
true. Use protected runner isolation, actual artifact attestation and the
existing signature/in-toto decision transport when required by the controller.
The gate validates the content-addressed report and its digest and binds
that digest in the existing signed decision statement. Verification of signed Outcome
Contract decisions requires the expected decision, environment and policy/plan
digest (`verify-decision --decision ... --environment ... --policy-digest ...`).
A local fixture exercises the generic path, including a separate temporal event
ordering property, but does not certify a real target deployment/controller.
The library cannot establish those external authorities by itself.

### Protected project-specific inventory extensions

Projects may add namespaced, versioned metadata to the **protected** inventory,
for example `extensions: {project/feature/v1: {...}}`. The DAT core does not
interpret project-specific semantics or discover validators from candidate
files. A protected controller independently registers the exact mandatory
`extension_validators` mapping of namespace to a
`ProtectedExtensionValidator(callback, ApprovedCode(root, inputs), digest)`
from the contract service. The callback implements
`(raw_extension, core_admission) -> normalized_JSON_object`. Its actual measured
closure and module-qualified entrypoint are independently reviewed and bound to
the extension digest, and the wrapper measures the closure before/after validation. The validator sees
the validated core operations, criteria, proofs and `approved_requirements`
(including reviewed historical supersessions), and must raise on unresolved or
invalid declarations. Unknown namespace, missing registered extension, invalid
shape or validator error blocks admission. Neither an extension nor a callback
grants semantic proof by itself.

Use `extension_lock(admission, inventory, extension_validators)` to preview
the exact declared+normalized metadata digests, then
`contract_lock(admission, extension_digests=preview)` for independently approved
lock review. Generation is not approval. Call
`admit(..., extension_validators=...)` against that protected lock. The admitted
`inventory_extensions` retains each exact declared/normalized object and its
digest; `extension_digests` binds every compiled leaf fingerprint and exact native
receipt scope. Mutation of
admitted metadata or mismatched approved lock is rejected. The controller can
pass the same registry to `select_affected` and `publish_graph`. Every actionable
`issue_native_receipt`, `evaluate_clause`, `evaluate_leaf`, `verify_phase`, and
`leaf_validator` call likewise requires the current protected registry for
extension-bearing inventories; missing or failed validation cannot prove a
clause or issue a receipt. For full completion, `complete(..., extension_validators=...)` revalidates the exact
retained extension and requires identical normalized result and digest before
fresh phase verification; missing/changed validator output is incomplete.
Native CLI planning admits no candidate-selected extension code. Existing
inventories without registered extensions retain their original lock format and
behavior.

### Where the controller API lives

The controller-facing functions live in the `outcomes` context, one feature per concern:
`load_catalog`, `select_affected` (`delivery_assurance/outcomes/contract/contract_service.py`),
`admit`, `contract_lock` and `plan_jobs` (`delivery_assurance/outcomes/contract/contract_domain.py`),
`compile_outcomes`, `graph_preview` and `policy_delta`
(`delivery_assurance/outcomes/outcome_graph/outcome_graph_domain.py`), `check_graph` and
`publish_graph` (`delivery_assurance/outcomes/outcome_graph/outcome_graph_service.py`),
`evaluate_clause`, `verify_phase` and `complete`
(`delivery_assurance/outcomes/phase_evidence/phase_evidence_domain.py`), `ProtectedFileEvidence`
and `leaf_validator` (`delivery_assurance/outcomes/phase_evidence/phase_evidence_service.py`), and
the native adapter above. Declarations are read by
`delivery_assurance/outcomes/outcome_declaration/outcome_declaration_service.py`.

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

## CI/CD integration and trust boundary

Run the gate as a required job or promotion step under a trusted workflow or deployment controller. Keep its exit status, and retain the entire log directory as a build artifact on both success and failure. Raw validator and tool logs inherit the sensitivity of the input evidence. Apply the same access controls and retention rules to the logs.

Supply the policy, TSF checkout and its validator code, the expected immutable candidate identity, and the expected environment from a protected source outside candidate-controlled execution. The TSF checkout may be a separate repository from the candidate. Use the CI controller's resolved checkout identity or an immutable artifact digest for the candidate and an authoritative environment identifier for the execution context.

Treat candidate-produced reports as inputs to verification. A trusted validator must verify their provenance, identity and result against a trusted producer or independently reproduce the check before it emits a completed result. Keep the trusted workspace, executable, environment, and run directory unwritable by candidate jobs and processes. The wrapper compares scope fields and outcomes. It authenticates the producer only when the policy requires [signed evidence](#require-signed-evidence), and it never isolates executed code. A plain receipt or CI exit code alone cannot establish evidence provenance.

### A complete CI pipeline

The jobs below show one arrangement for a merge decision. Run them in a protected workflow, and keep the policy, runner, workspace, and evidence directory out of reach of candidate jobs.

```sh
set -eu
# CANDIDATE and BASE are full commit IDs from the CI controller. ARTIFACT is the built release.
ARTIFACT_DIGEST="sha256:$(shasum -a 256 "$ARTIFACT" | cut -d' ' -f1)"

# 1. Static checks: cheap, run first. Compare trusted files with the base commit.
delivery-assurance criteria --root . --test-results reports/junit.xml
delivery-assurance fingerprints --policy assurance/policy.json --inputs assurance/policy.inputs.json
delivery-assurance policy-diff --policy assurance/policy.json --repo . --base "$BASE" \
  --inputs assurance/policy.inputs.json --plan assurance/system-plan.json \
  --runner assurance/runner.json

# 2. Evidence: one producer run per gated test, after the build, into one fresh directory.
#    The build receipt ties the source commit to the artifact digest.
delivery-assurance pytest-evidence --root . --runner assurance/runner.json \
  --artifact "$ARTIFACT" --candidate "$CANDIDATE" --provenance "$BUILD_RECEIPT" \
  --environment "$ENVIRONMENT" --criterion importer.SC1 \
  --test tests/test_importer.py::test_rollback --output "$EVIDENCE"
export DELIVERY_ASSURANCE_PYTEST_EVIDENCE_DIR="$EVIDENCE"

# 3. Decision: block on any nonzero exit, and keep the logs either way.
delivery-assurance systems --plan assurance/system-plan.json --repo . --base "$BASE" \
  --candidate "$CANDIDATE" --artifact-digest "$ARTIFACT_DIGEST" --environment "$ENVIRONMENT" \
  --runner-digest "$RUNNER_DIGEST" --sensitivity-receipts "$RECEIPTS" --log-dir "$LOGS"
```

Affected mode needs commit IDs for `--candidate` and `--base`, so evidence for a source candidate carries a build receipt (see [Run and validate a pytest evaluation](#run-and-validate-a-pytest-evaluation)). Load the plan and policies from the trusted base, or require `policy-diff` to pass first as above. Otherwise a pull request could loosen the plan it is judged by.

Upload `$LOGS` as a build artifact even when a step fails. Link its summary.md from the review so approvers can see the evidence behind the decision.

## Troubleshooting

Before reading individual messages, run `delivery-assurance doctor` with the gate's `--workspace`, `--policy` and `--decision`. It names each setup problem with its fix, such as `trudag` missing its validator plugin, uncommitted graph items, a required evaluation without an item, or a preset `DELIVERY_ASSURANCE_RESULTS_FILE`.

| Message | Cause | Fix |
| --- | --- | --- |
| `missing validator result` | The validator raised, timed out, or did not append to `DELIVERY_ASSURANCE_RESULTS_FILE` | Read `score.log` in the run directory. A validator must append one JSON line for each completed evaluation. |
| `missing trudag score` | The evaluation is not in the graph, or the graph scored another item | Check that the evaluation ID in the policy exists in the TSF workspace. |
| `stale or mismatched evidence scope (fingerprint)` | The check or its inputs changed after the evidence was produced | Run `fingerprints --write`, get the policy change reviewed, then produce fresh evidence. |
| `stale or mismatched evidence scope (candidate)` | The evidence describes another build | Produce evidence for the artifact you are about to ship. |
| `stale or mismatched evidence scope (runner_digest)` | The evidence came from another runner specification | Pass the digest that `pytest-evidence init` printed, or produce evidence with the approved runner. |
| `declare required evaluation IDs for decision 'merge'` | The policy has no entries for that decision | Add the entry printed by `criteria --from-test`, or check `--decision`. |
| `pytest harness differs from the approved digest` | A test, fixture, or helper changed after approval | Review the change, then rerun `pytest-evidence init` and update the runner digest. |
| `sensitivity: fault F was undetected` | The test passed with the fault in place | Strengthen the test until it fails under the fault, then produce new receipts. |
| `sensitivity: fault F receipt is stale` | The evaluation or the fault changed since the receipt was written | Rerun `pytest-evidence sensitivity`. |
| `signature: evidence record ... is unsigned` | The policy requires signing and no `<record>.sigstore.json` exists | Sign the record in CI with `sigstore sign` or `sigstore attest`. |
| `weakening ... - needs approval` | `policy-diff` found a change that loosens the policy | Add the printed approval entry with a review record, or revert the change. |

Each run directory under `--log-dir` holds the full tool output for diagnosis. Start with summary.md, then the command logs it points to.

## Test

```sh
uv run --locked python -m unittest discover -s tests -t . -v
```

With `trudag` on `PATH` or `TRUDAG_TEST_CLI` set to its executable, the suite also checks a real TSF graph. It exercises a fresh pass, a verified contradiction, a validator exception, and stale evidence after relinking.

## Development checks

Use [uv](https://docs.astral.sh/uv/) to install the locked development dependencies. Install the pinned TruDAG version listed above and set `TRUDAG_TEST_CLI` to its absolute executable path before running the full suite.

```sh
uv sync --locked --python 3.11
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv run --locked coverage run -m unittest discover -s tests -t . -v
uv run --locked coverage report
uv run --locked python scripts/check_evidence_mutations.py
```

Code lives in contexts and features: `delivery_assurance/<context>/<feature>/<feature>_<layer>.py` with the layers `domain` (pure), `service`, `cli` (the command handler) and `validator`, plus private `gateways/` for external programs. `platform/` holds plumbing with no domain. Each context's `commands()` names its commands, and `delivery_assurance/main.py` dispatches to them. Tests mirror the tree under `tests/<context>/<feature>/`.

Measure startup, gate, systems, and criteria resource use with `uv run --locked python scripts/measure_resources.py --trudag "$TRUDAG"`. [Resource budgets](docs/resource-budgets.md) records the representative workloads, budgets, and measured baseline.

Ruff enables all stable rule families with exceptions documented in `pyproject.toml` and at individual call sites. Mypy runs in strict mode on the package and demo with Python 3.11 as the target. Coverage includes branches and Python subprocesses launched by the CLI tests. The full suite must reach 94% combined line and branch coverage.

The test suite includes Hypothesis properties for evidence scope, harness snapshots, and toolchain code changes. The mutation check disables selected guards in temporary copies and requires the corresponding property suite to fail with an assertion.

Last checked at: 2026-12-06T05:49:41Z
