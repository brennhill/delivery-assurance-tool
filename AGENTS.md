# Coding standards

## Folder structure

- Lay out code by context and feature: `delivery_assurance/<context>/<feature>/<feature>_<layer>.py`, layers `domain` (pure, no I/O), `service`, `cli` and `validator`, and private `gateways/` for Git, pytest, TruDAG and Sigstore. `platform/` is plumbing with no domain.
- A feature reaches another feature only through its `<feature>_service` or `<feature>_domain`; a gateway is constructed by its own feature's service (for example `sigstore_verifier()`). Each context's `__init__.py` holds only `commands()`, which imports a `<feature>_cli` module when its command runs. Public names are unique across the package (`gate_cli_main`, not `main`); no barrels.
- Keep `tests/<context>/<feature>/` mirroring the source, a fixtures folder under tests for reusable static inputs, and `examples/` for runnable workflows. Keep build artifacts, captured logs, and generated evidence out of source directories.

## Structure and ownership

- Organize modules by responsibility. Give each rule, format, and state transition one owner. Expose a small interface and keep implementation details private.
- Keep CLI entry points thin. Parse arguments, call the application logic, and translate results into messages and exit codes. Keep decision logic callable without a CLI, subprocess, or filesystem.
- Separate policy decisions from I/O. Put filesystem, subprocess, and external-tool interactions behind focused functions. Pass dependencies explicitly when callers or tests need to substitute them.
- Use plain functions for stateless behavior and dataclasses for related fields with a stable shape. Introduce classes and interfaces when they encapsulate state, enforce an invariant, or support distinct implementations.
- Prefer straight-line code and early returns for invalid inputs. Extract a helper when it names a meaningful operation or centralizes a rule. Keep changes focused and avoid formatting unrelated code.

## Common interfaces

- Give command handlers a typed request and return a typed result. Write terminal output and map outcomes to exit codes at the CLI boundary. Keep human-facing text out of control flow.
- Have verifier adapters accept a request carrying the expected candidate, evaluation identity and definition, environment, and execution limits. Return a result with an explicit outcome, observed scope, evidence location, and diagnostic details. Keep tool-specific reports and exit codes inside the adapter. Model a verified contradiction and an incomplete check as distinct outcomes.
- Reuse a subprocess interface that accepts an argument list, working directory, timeout, and log destination. Return execution status and artifact locations. Keep result parsing with the adapter that understands the tool's format.
- Use a dataclass for structured requests and results. Use a callable or `Protocol` for replaceable behavior when more than one implementation or a test substitute needs the same contract.

## Naming and formatting

- Follow PEP 8 conventions. Use snake_case for functions, methods, variables, and modules, `CapWords` for classes, and `UPPER_CASE` for constants. Prefix private module functions and attributes with an underscore.
- Use verb phrases for operations such as load_policy and verify_evidence, and nouns for values such as candidate_digest. Name booleans as predicates, such as is_complete or has_counterexample.
- Use the vocabulary of the domain consistently. Make distinctions visible in names, especially expected versus observed values, identifiers versus paths, and candidates versus artifacts. Include units when they matter, as in `timeout_seconds`.
- Use four spaces for indentation. Group standard-library, third-party, and local imports separately. Wrap long expressions at natural boundaries. Write comments for rationale or invariants and docstrings for public contracts whose behavior needs explanation.

## Types, boundaries, and errors

- Annotate parameters and return values on new or changed interfaces between modules. Use explicit types for records and outcomes that cross those interfaces. Use named outcomes when callers must distinguish several states.
- Validate external data at the boundary and pass validated values inward. Preserve the difference between absent, invalid, and valid values. Treat evidence and reports as untrusted until their provenance and scope have been verified.
- Catch specific exceptions where code can recover or add useful context. Keep diagnostics actionable and preserve the original cause. Distinguish a verified failure from a check that could not complete.
- Pass subprocess arguments as a list, set an explicit working directory and timeout, and handle launch failures separately from command results. Keep sensitive inputs out of diagnostics.
- Make generated output deterministic. Validate changes before writing, publish individual files atomically where readers can observe partial writes, and make multi-file operations safe to retry.

## CLI performance and resource limits

- Keep startup and `--help` independent of repository scans, network calls, and external executables. Load command-specific modules when the selected command needs them. Determine the affected scope before launching verifiers in commands that support partial verification.
- Stream subprocess output to log files and hashes from fixed-size chunks. Read line-oriented reports incrementally. Retain the records needed for the decision and put explicit size limits on non-streamable inputs. Treat a limit breach as incomplete and report the input and limit.
- Walk each input tree once per run where practical. Index records by stable ID for repeated lookups. Reuse parsing and hashing within a run. Reuse results across runs only when the cache key covers the candidate and every input that can change the result.
- Run verifiers serially by default. When adding parallel execution, bound worker count and queued work, and account for subprocesses that use their own threads. Set a per-tool timeout and use a command-wide deadline when invoking multiple tools can exceed the CI budget. On timeout or cancellation, stop child processes and retain available diagnostics.
- Set explicit CI budgets for elapsed time, CPU, peak memory, and log storage using representative workloads and supported runner capacity. Enforce hard CPU and memory ceilings for external verifiers through runner or container limits. Classify exhaustion as incomplete. Record the workload, tool versions, runner capacity, and measured baseline alongside the budgets.
- For changes to startup, discovery, parsing, or execution, measure the affected path before and after the change. Use `--help` for startup, an affected-system run for selection, and a representative large report or noisy verifier for resource usage. Track elapsed time, peak memory including subprocesses, and subprocess count as applicable. Keep timing assertions out of unit tests.

## Verification

- Test behavior at the owning boundary using the smallest fixture that demonstrates it. Cover invalid inputs and failure paths when callers depend on those outcomes.
- Keep unit tests deterministic and independent of installed external tools. Use integration tests for subprocess and tool contracts, and exercise the CLI when changing flags, diagnostics, or exit statuses.
- Run the Ruff lint and format checks, strict mypy, and branch coverage commands in the README. Check whether applicable integration tests ran. Keep lint exceptions specific and explain why they apply.

Last checked at: 2026-12-05T21:52:11Z
