---
name: map-subsystems
description: Recursively map an application or one named subsystem into owned children for assurance and affected CI checks. Use before onboarding or when subsystem boundaries or dependencies change.
license: Apache-2.0
---

# Map subsystems

Map the application or a named subsystem. Reuse the application's architecture index and versioned system plan. Keep the same plan when revisiting a branch.

1. Resolve the requested root by its existing subsystem ID or context name. Default to the application root. For an isolated branch, read its parent boundary and the surrounding map only far enough to locate external producers and consumers.
2. Discover the root's immediate children by tracing a consequential workflow from its public entry point to its observable outcome. For each proposed child, inspect one implementation owner, one caller, and one behavioral test or operating signal. Locate durable writes, external effects, and retry or failure paths. Trace direct dependencies through public contracts, shared storage, job delivery, configuration, or deployed services. Keep cross-boundary edges visible even when the other end is outside the requested branch. Record one failure the user would notice and where a check could observe it.
3. Ask the human who owns one concrete cross-boundary outcome and which consumers could break if its contract changed. Describe the observed flow and invite their answer before showing your recommendation. Compare the answer with the call path. Present the immediate children, owners, direct edges, and one change that illustrates the resulting selection. Wait for their confirmation before updating the map. When interaction is unavailable, leave that layer pending and return the question.
4. Record the confirmed parent and children in the existing architecture index. Recurse into each confirmed child that contains distinct outcomes worth verifying independently. Repeat steps 2 and 3 at that child. Stop at a boundary with one clear outcome owner, an entry point, and a way to verify it independently, or at the requested depth. Mark unresolved descendants pending so a later invocation can start there.
5. Update the shared executable plan using the [system-plan reference](references/system-plan.md). Preserve the stable IDs and mappings for other branches. Check the routing for an internal change, a change that affects a consumer outside the branch, and a shared or unmapped change. When the required graphs and policies exist, save the observed selection from the selection.json the systems command writes to its run directory. Identify pending graph or policy setup.

Return the branch's children in traversal order with their stable IDs, owners, entry points, dependencies, and candidate guarantees. For the next confirmed subsystem, include the observed failure path and the test or operating signal for [onboard-subsystem-assurance](https://github.com/brennhill/delivery-assurance-tool/tree/main/skills/onboard-subsystem-assurance). Identify the next pending branch to map, if any. Use the same mapping skill again to start at any named child.

Last checked at: 2026-12-05T21:52:11Z
