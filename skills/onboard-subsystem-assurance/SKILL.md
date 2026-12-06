---
name: onboard-subsystem-assurance
description: Onboard one mapped subsystem onto executable assurance. Interview its human owner, link a durable guarantee to a real test, and prove the local gate detects a contradiction and stale evidence.
license: Apache-2.0
---

# Onboard subsystem assurance

Start with one subsystem from the approved system plan. If its ownership or dependency boundaries are still unresolved, use [map-subsystems](https://github.com/brennhill/delivery-assurance-tool/tree/main/skills/map-subsystems) first.

1. Read the subsystem owner, a real entry point, a direct caller, and one candidate behavioral check. Trace the relevant state change or external effect and where it can be observed independently. Work through the [proof and gate reference](references/proof-and-gate.md) when choosing or wiring evidence. Pick a concrete failure scenario and describe its consequence for a user or downstream system.
2. **Get the human's prediction.** Describe the scenario and ask what should happen under healthy dependencies and under a plausible failure. Present facts without offering a preferred verdict or an approval default. Wait for an actual human answer before drafting the guarantee. If interaction is unavailable, return the unanswered question and mark review pending.
3. Show the proposed durable invariant, scope, exceptions, and independent observation. If a check exists, name the exact test, its entry point, failure trigger, assertion, and any material gap. If coverage is missing, draft the fixture, fault to induce, and observable assertion. Ask the human which failure should block promotion and what evidence would change their mind. Resolve differences with a concrete counterexample. Wait for their decision before treating the invariant or its evidence policy as approved. Preserve an unresolved disagreement as pending.
4. Reuse or write a check that exercises the real entry point and compares the observed outcome with expectations set independently of the implementation. Build the claim and leaf evaluation in the subsystem's TSF graph. Add the required evaluation to the subsystem decision policy and wire its trusted validator to the observed evidence. Use the project's owner-approved procedure to preserve the human decision with the invariant and policy.
5. Run the real gate on the baseline, a deliberate contradiction, and stale evidence. When practical, make a targeted implementation mutation in a disposable checkout and verify that the behavioral assertion detects it. Interpret exits using the [proof and gate reference](references/proof-and-gate.md). Keep a genuine baseline failure visible and record the observed blocker. Restore any isolated fault injection and retain the evidence and exact rerun commands.
6. Show the owner the observed counterexample and the evidence the gate used. Ask whether that evidence covers their decision and what material gap remains. Record the reviewed invariant, evidence policy, and rerun commands through the protected review workflow. Wire enforcement once the proof is repeatable and the owner authorizes it. Until then, report the local evidence and the pending approval or coverage gap.

Every human decision comes from the human owner. The agent may prepare the record from their response. A protected review or authoritative approval record is required for material changes to a guarantee, its exceptions, or required evidence. Keep pending claims and evidence gaps visible.

## Start before implementation

For new behavior, run the owner interview and draft the evidence graph before changing production
code. Use the edge-case prompts to agree on the observable results, failure behavior and recovery.
Make the acceptance checks executable at the boundary that controls the outcome. If a race,
retry or crash has consequential orderings, build and challenge the bounded model during design.
Record the owner-approved expectations before implementation, then collect candidate-bound results
when the code exists. For an existing subsystem, run the same inquiry on current behavior and
reproduce suspected gaps before changing it.

## Explore behavior and coverage

Use the [edge-case interview reference](references/edge-cases.md) to build the initial evidence graph from the owner's observable expectations. Walk through success,
refusal and recovery from each entry point. Ask concrete questions about empty and oversized inputs,
resource saturation, abrupt worker loss (including OOM kills), concurrent changes, cancellation,
replay and dependency failures. For each applicable case document the limit or failure point,
allowed durable effects, recovery owner and independent observation. Show unresolved expectations
and missing evidence in the graph.

For modeled guarantees, use the state graph and counterexamples to challenge those expectations.
Trace each action to the actual caller, state writer and transaction boundary. Audit all writers
and entry points that can affect the invariant, including paths omitted by the model. Tie each
material gap to an executable check or a pending evidence item. Update the specification with the
owner when model exploration or code inspection exposes a behavior decision.

Use bounded resource tests for memory, time and input limits. Inject worker loss at meaningful
durability boundaries in an isolated runtime and verify recovery through the real caller. A model
can explore the ordering of a crash and a commit. Runtime evidence establishes where the process
actually stops, what remains durable and how much work is recovered. Verify rejection or bounded
processing at the declared limit and just above it.

## Formal verification

Use [create-formal-verification](../create-formal-verification/SKILL.md) by default for guarantees
that depend on concurrent actions, retry ordering or crash recovery. Pair the bounded model
evaluation with an implementation check through the real entry point. If modeling is
inapplicable, record the reason in the assurance case. When covered behavior or its evidence
changes, use [maintain-formal-verification](../maintain-formal-verification/SKILL.md).

## Criteria-generated claims

`delivery-assurance criteria --emit-tsf` turns a repository's documented success criteria into generated claims and leaf evaluations whose evidence is the linked tests. Those cover breadth: every stated criterion has a current test. This skill covers depth for the guarantees that matter most: an owner's prediction, a failure scenario and independent evidence. Keep interview-created claims as hand-written items; the generator never rewrites them. When an interview sharpens a generated criterion, change the requirement document and its tests, and regenerate, rather than editing the generated item.

Last checked at: 2026-12-06T05:49:41Z
