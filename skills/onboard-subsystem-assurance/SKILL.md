---
name: onboard-subsystem-assurance
description: Onboard one mapped subsystem onto executable assurance. Interview its human owner, link a durable guarantee to a real test, and prove the local gate detects a contradiction and stale evidence.
license: Apache-2.0
---

# Onboard subsystem assurance

Start with one subsystem from the approved system plan. If its ownership or dependency boundaries are still unresolved, use [map-subsystems](https://github.com/brennhill/delivery-assurance-tool/tree/main/skills/map-subsystems) first.

1. Read the subsystem owner, a real entry point, a direct caller, and one candidate behavioral check. Work through the [proof and gate reference](references/proof-and-gate.md) when choosing or wiring evidence. Pick a concrete, consequential scenario in which the subsystem might claim success with work missing, changed, or duplicated.
2. **Get the human's prediction.** Describe the scenario and ask what should happen under healthy dependencies and under a plausible failure. Present facts without offering a preferred verdict or an approval default. Wait for an actual human answer before drafting the guarantee. If interaction is unavailable, return the unanswered question and mark review pending.
3. Show the proposed durable invariant, scope, exceptions, and independent observation. Ask the human which failure should block promotion and what evidence would change their mind. Resolve differences with a concrete counterexample. Wait for their decision before treating the invariant or its evidence policy as approved. Preserve an unresolved disagreement as pending.
4. Reuse or write a check that exercises the real entry point and compares the observed outcome with expectations set independently of the implementation. Build the claim and leaf evaluation in the subsystem's TSF graph. Add the required evaluation to the subsystem decision policy and wire its trusted validator to the observed evidence. Use the project's owner-approved procedure to preserve the human decision with the invariant and policy.
5. Run the real gate on the baseline, a deliberate contradiction, and stale evidence. Interpret exits using the [proof and gate reference](references/proof-and-gate.md). Keep a genuine baseline failure visible and record the observed blocker. Restore any isolated fault injection and retain the evidence and exact rerun commands.
6. Show the owner the observed counterexample and the evidence the gate used. Ask whether that evidence covers their decision and what material gap remains. Record the reviewed invariant, evidence policy, and rerun commands through the protected review workflow. Wire enforcement once the proof is repeatable and the owner authorizes it. Until then, report the local evidence and the pending approval or coverage gap.

Every human decision comes from the human owner. The agent may prepare the record from their response. A protected review or authoritative approval record is required for material changes to a guarantee, its exceptions, or required evidence. Keep pending claims and evidence gaps visible.

## Formal verification

Use [create-formal-verification](../create-formal-verification/SKILL.md) by default for guarantees
that depend on concurrent actions, retry ordering or crash recovery. Pair the bounded model
evaluation with an implementation check through the real entry point. If modeling is
inapplicable, record the reason in the assurance case. When covered behavior or its evidence
changes, use [maintain-formal-verification](../maintain-formal-verification/SKILL.md).

## Criteria-generated claims

`delivery-assurance criteria --emit-tsf` turns a repository's documented success criteria into generated claims and leaf evaluations whose evidence is the linked tests. Those cover breadth: every stated criterion has a current test. This skill covers depth for the guarantees that matter most: an owner's prediction, a failure scenario and independent evidence. Keep interview-created claims as hand-written items; the generator never rewrites them. When an interview sharpens a generated criterion, change the requirement document and its tests, and regenerate, rather than editing the generated item.
