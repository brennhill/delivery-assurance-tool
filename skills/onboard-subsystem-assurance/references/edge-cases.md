# Explore edge cases with the subsystem owner

For each material scenario, record the caller's expected outcome, forbidden effects, durable
state, owner of recovery, affected entry points and writers, assumptions and bounds, executable
evidence and verdict. Record why a category is inapplicable. Leave undecided outcomes and
missing evidence open. Ask the owner about concrete sequences before proposing a rule.

| Scenario | Ask and record | Evidence |
| --- | --- | --- |
| Success and partial completion | What durable work must exist before success? What is visible while the outcome is unknown? | Exercised entry point and independent readback |
| Conflicting edits and late workers | What wins when writes overlap or a resource is deleted and recreated? | TLC ordering checks and coordinated database transactions |
| Lost response and replay | What identifies the same intent? What if payload, authority, or retention changes before replay? | TLC transition checks and actual replay at the storage and provider boundaries |
| Crash, kill and partial writes | What survives abrupt loss before and after each durable write or external effect? Who cleans up incomplete work? | TLC crash schedules and isolated process-loss and recovery tests |
| Cancellation, deadlines and time | Does expiration stop the operation or the caller's wait? What happens on late completion, lease expiry or clock skew? | TLC ordering checks, controlled clocks and actual cancellation boundaries |
| Progress and recovery | Under what conditions must work finish? What bounds retries and who intervenes? | TLC liveness with explicit fairness assumptions and outage recovery tests |
| Input cost | What bounds bytes, expanded bytes, depth, cardinality, fan-out and work? | At-limit and over-limit cases, parser fuzzing and worst-case resource measurements |
| Aggregate load | How is work isolated across callers? What limits queue growth and what happens as overload subsides? | Load and soak tests with measured resource limits and backlog recovery |
| Dependency uncertainty | What if a provider returns malformed success or reports a different outcome later? Which observation is authoritative? | Contract tests, injected failures and reconciliation |
| Authority and isolation | When is authority checked again? What may each tenant observe after revocation or replay? | Caller and tenant matrix, runtime authorization tests, and lifecycle modeling where needed |
| Old data, rollout and rollback | Which persisted versions and mixed deployments must interoperate? What happens if a migration stops midway? | Representative fixtures and migration, mixed-version and rollback tests |
| Hidden writers | Can a job, import, admin operation or repair tool bypass a guarantee? | Writer inventory, model-to-code review and regression tests by distinct path |
| Diagnosis and repair | Can a user or operator distinguish running, failed, uncertain and complete work? Can repair be performed safely twice? | Readback, alerts, reconciliation and recovery drills |

Use the examples to discover material cases, then record the relevant scenarios in the evidence
graph. Revisit the graph when a counterexample, code audit, or runtime check exposes a missing
transition or expectation.

Last checked at: 2026-12-06T05:50:08Z
