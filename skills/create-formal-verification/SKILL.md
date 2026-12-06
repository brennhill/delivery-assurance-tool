---
name: create-formal-verification
description: Create a bounded TLA+ evaluation and connect it to an owner-approved Delivery Assurance guarantee.
license: Apache-2.0
---

# Create formal verification

For a new design, create and challenge the model before implementing the behavior. Derive tests
from consequential traces and write them before the fix or feature. For an existing path, run the
real-boundary check against the current code first.

1. Start with one guarantee whose failure depends on concurrency, retries, crashes, or another ordering of state changes. Follow the [onboarding skill](../onboard-subsystem-assurance/SKILL.md) for owner decisions and enforcement approval.
2. Identify the real entry point, owning operations, transaction boundaries, and source of truth. Model the relevant actions and invariant in TLA+. Record finite bounds, assumptions, fairness when applicable, and omissions. Map each model action to the implementation and document the revision reviewed.
3. Run `delivery-assurance tlc` on the model. Temporarily remove a guard and require a counterexample that violates the named invariant. Restore the guard and rerun. Describe the sequence as caller actions and visible outcomes.
4. Replay the ordering through the real entry point. Check that the implementation test detects a corresponding planted fault where practical.
5. Add a TSF leaf for the model and pair it with the real-boundary evaluation. Use a protected validator to bind the verdict to the candidate, environment, tool, model, configuration and imported modules. Verify healthy, contradictory, and stale evidence before seeking approval for the required evaluation.

Last checked at: 2026-12-06T05:50:08Z
