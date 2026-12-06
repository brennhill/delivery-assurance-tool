---
name: maintain-formal-verification
description: Reconcile a Delivery Assurance TLA+ evaluation with implementation and policy changes.
license: Apache-2.0
---

# Maintain formal verification

1. Read the guarantee, covered operations, assumptions, model bounds, decision policy and last reviewed revision. Inspect the diff across moved code, new writers, transaction boundaries and dependencies before relying on an old verdict.
2. Establish the baseline with `delivery-assurance tlc`. If a counterexample appears, map it to real actions and check the real boundary. Record whether it reveals a modeling discrepancy or an implementation violation.
3. Update the model and test to reflect approved behavior. Preserve the underlying property and effective coverage. Seek protected owner approval for changes to a guarantee, exceptions, or required evidence.
4. Demonstrate that the model still catches a planted defect and that the real-boundary evidence supports the same guarantee. Rerun affected evaluations and check that stale evidence is rejected by the gate.
5. Advance the reviewed revision only when the mapping and evaluation are current. Record missing or inconclusive evidence as incomplete.

Last checked at: 2026-12-06T05:50:08Z
