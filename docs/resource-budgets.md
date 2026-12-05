# Resource budgets

These budgets cover the wrapper and its subprocesses on representative workloads. Your validators and verifiers add their own cost. Bound those with runner or container CPU and memory limits, and set `--deadline` so one gate invocation cannot exceed the CI job budget. The gate reports an exhausted limit as incomplete (exit 2).

## Workloads

`scripts/measure_resources.py` builds every workload from the synthetic TSF example and runs each one in a fresh probe process. It reports the median of the repeated runs.

| Workload | What runs |
| --- | --- |
| `startup-help` | `delivery-assurance --help` |
| `gate-pass` | Single-graph gate: lint and score one evaluation that passes |
| `systems-all` | `systems --all` across four independent graphs |
| `systems-affected` | `systems --base`: a change in one system selects that system and its two downstream dependents |
| `criteria-scan` | `criteria --no-lock` over 200 requirement documents (1,000 criteria) and 2,000 test files |

Subprocess counts include TruDAG's own Git calls, counted through `PATH` shims. Peak RSS is the largest single process, as `getrusage(RUSAGE_CHILDREN)` reports it. Log bytes are everything under `--log-dir`.

## Budgets

The budgets assume a two-vCPU CI runner with 7 GB of memory. They allow about three times the reference measurements below.

| Workload | Wall time | Peak RSS | Subprocesses | Logs |
| --- | --- | --- | --- | --- |
| `startup-help` | 0.25 s | 64 MiB | 0 | 0 |
| `gate-pass` | 5 s per graph | 256 MiB | 1 lint + 1 score per graph, plus TruDAG's own calls | 1 MiB per graph, excluding validator output |
| `systems-*` | 5 s per selected graph | 256 MiB | 1 Git diff + 1 Git root check per selected graph, plus the gate's | 1 MiB per selected graph |
| `criteria-scan` | 1 s per 2,000 test files | 128 MiB | 0 | 0 |

Treat a run that exceeds a budget as a regression to investigate. Validator, TruDAG, and Git output streams to log files in fixed-size chunks. The wrapper reads only the score dump, validator results, and Git output it needs, and it reads them within explicit size limits (64 MiB for a Git diff and 1 MiB for TruDAG graph-edit output). Exceeding a limit makes the decision incomplete.

## Reference baseline

Measured on 2026-12-05 with Python 3.11.15, TruDAG 2026.1.28.post1, and Git on macOS. The machine was an Apple M5 Max with 18 CPUs and 128 GB of memory. Each workload ran five times; the table gives the median.

| Workload | Version | Wall | Child CPU | Peak RSS | Subprocesses | Log bytes |
| --- | --- | --- | --- | --- | --- | --- |
| `startup-help` | 0.3.1 (flat modules) | 0.028 s | 0.026 s | 23.0 MiB | 0 | 0 |
| | 0.4.0 (package) | 0.029 s | 0.027 s | 23.2 MiB | 0 | 0 |
| `gate-pass` | 0.3.1 | 0.93 s | 0.84 s | 93.9 MiB | 15 | 1,063 |
| | 0.4.0 | 0.91 s | 0.82 s | 93.4 MiB | 15 | 1,063 |
| `systems-all` | 0.3.1 | 3.56 s | 3.30 s | 93.6 MiB | 64 | 4,638 |
| | 0.4.0 | 3.73 s | 3.36 s | 93.7 MiB | 64 | 4,973 |
| `systems-affected` | 0.3.1 | 2.63 s | 2.46 s | 93.3 MiB | 49 | 3,620 |
| | 0.4.0 | 2.63 s | 2.41 s | 93.6 MiB | 49 | 3,891 |
| `criteria-scan` | 0.3.1 | 0.100 s | 0.099 s | 24.8 MiB | 0 | 0 |
| | 0.4.0 | 0.105 s | 0.103 s | 24.8 MiB | 0 | 0 |

In 0.4.0 the systems logs grew slightly because Git output now goes to the run directory instead of memory. Rerun the script on your supported runner, record the result here, and adjust the budgets to that capacity.

Last checked at: 2026-12-05T21:52:18Z
