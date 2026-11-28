---
name: map-subsystems
description: Map an existing application into owned subsystems for assurance and affected CI checks. Use before onboarding the first subsystem or when its ownership, source paths, or dependencies change.
license: Apache-2.0
---

# Map subsystems

Produce one versioned system plan for Delivery Assurance Tool and identify the first subsystem to onboard.

1. Find the source repository, established context names, public entry points, and existing plan. Reuse the existing plan when present. For each proposed subsystem, inspect one implementation owner, one caller, and one behavioral test or operating signal. Trace direct dependencies through public contracts, shared storage, job delivery, runtime configuration, or deployed services. Record uncertain edges separately for the owner to resolve.
2. Ask the human which subsystem owns a concrete cross-boundary outcome and which consumers could break if its contract changed. Choose the example from the repository. Describe the observed flow and withhold your ownership recommendation until the human answers. If interaction is unavailable, leave the map pending and return the question.
3. Compare their answer with the observed call path. Present the proposed systems, owners, direct edges, and one example of the checks a change would trigger. Ask the human to resolve disputed ownership and confirm the boundaries. Update the existing map after that confirmation.
4. Use the [system-plan reference](references/system-plan.md) when writing or updating the plan. Keep one graph per owned subsystem. Each graph runs from its own Git root. Name mapped consumers in `depends_on` and use `global_paths` for shared or governance inputs that affect all systems.
5. Walk through the expected selection for a subsystem change, a change to a shared input, and a change outside all mapped paths. When the mapped graphs and policies exist, run the relevant commands and report the observed selection from `selection.json`. For a fresh map, list which graph roots and policies still need to be created and keep application-wide enforcement pending.

Hand off the confirmed subsystem ID, owner, entry point, direct dependencies, and a candidate guarantee to [onboard-subsystem-assurance](https://github.com/brennhill/delivery-assurance-tool/tree/main/skills/onboard-subsystem-assurance). Map shared dependencies now. Onboard one subsystem at a time.
