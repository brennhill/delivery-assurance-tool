# Proof and gate reference

## Choose evidence

Start from an existing owned test, BDD scenario, or reproducible probe. The assertion should test the effect a user depends on, such as a durable output, a recorded transfer, or a denial. Establish the expected result from the approved fixture or an independent observation of required inputs. For a generation pipeline, compare the expected output identities with artifacts that can be read after the run. A succeeded status by itself is insufficient evidence of completion.

Use a controlled local fault to check sensitivity. For example, omit a required output while retaining an otherwise successful response. The expected result is a failed behavioral assertion and a blocking assurance decision. Run faults against disposable fixtures and test services. Preserve authority, spending limits, and durable production data.

For an importer that writes two related records, trace the public import entry point through both writes and the rollback path. Ask the owner what a rejected row should leave behind if the second write fails. If the owner requires atomicity, look for a test that injects that failure and queries the database for both records. A test that checks only the error response leaves the rollback unobserved. Draft the missing query assertion and exercise it against a disposable database. A mutation that retains the first record while still returning the same error should fail the assertion.

## Wire one durable case

1. Use the mapped graph workspace and follow the tool's [local setup](https://github.com/brennhill/delivery-assurance-tool/tree/v0.2.0#run-locally). For a new graph, create an independent Git root, initialize it with `trudag init`, and add the owned claim and a linked normative leaf evaluation. The [synthetic demo](https://github.com/brennhill/delivery-assurance-tool/blob/v0.2.0/examples/demo.py) shows graph setup and review commands.
2. Use a trusted validator outside candidate control. Verify the evidence's producer, observed candidate, environment, evaluation inputs, and genuine completed outcome. Emit the documented [validator result](https://github.com/brennhill/delivery-assurance-tool/tree/v0.2.0#policy-and-validator-results). Derive the fingerprint from the actual evaluation definition and relevant inputs. An unverified artifact stays incomplete.
3. Bind the guarantee and evidence policy to the owner's decision through the project's protected review channel. Keep the invariant IDs, policy and precise checks versioned. Record the human's identity through that channel and the revision they approved. If the channel is unavailable, report approval as pending. Material changes to the guarantee, exceptions, or evidence rules require fresh review.
4. For the first ready subsystem, run the gate directly using `--workspace`, `--policy`, and `--decision`, or use `systems --system <id>` with the mapped plan. Affected and application-wide checks require every selected subsystem to be configured. Consult the [trust boundary](https://github.com/brennhill/delivery-assurance-tool/tree/v0.2.0#cicd-integration-and-trust-boundary) before adding a CI decision.

## Check the outcomes

| Run | Expected result |
| --- | --- |
| Healthy candidate with current verified evidence | Exit 0 with empty terminal output. |
| Controlled contradiction with a completed, current evaluation | Exit 1 with the required evaluation ID and evidence location. |
| Evidence from a different candidate or evaluation revision | Exit 2 with an incomplete or stale-evidence diagnosis. |

Keep each run's raw log and evidence. If a controlled run produces a different result, explain why and leave the case incomplete until the check demonstrates the intended behavior.

Last checked at: 2026-12-05T21:52:18Z
