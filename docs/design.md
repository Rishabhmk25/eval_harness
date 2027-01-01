# Reading an evaluation trace

## Why can a passing patch be a failed trial?

The [ReAct loop](../harness/adapters/react.py) dispatches tools requested on the final allowed model call. If the agent still requests tools on call ten, it cannot take another turn to finish. A file written earlier or in that last turn may already be correct. The [runner](../harness/runner.py) can collect and grade that file while recording `limit_exceeded` as the primary outcome.

Read three fields together. `correctness` answers whether the grader accepted the submitted work. `within_budget` answers whether the attempt satisfied the budget rule. `outcome` is the result used in the benchmark. An attempt with no grade has unknown correctness. Changing the benchmark to accept a correct patch at the deadline would be a new scoring policy.

## What happens if the provider times out?

An agent sees one logical call. The provider may receive several transmissions because of retries. Before a transmission, the [client](../harness/llm.py) estimates the input, clamps the output allowance to the remaining trial budget, and reserves the combined amount under the account limits. The [admission journal](../harness/budgets.py) records the hold before the send. The gateway waits for the runner to acknowledge persistence.

A confirmed response replaces the estimate with reported usage. A request cancelled before sending releases its reservation. A timeout after dispatch leaves the hold open because the provider may have processed the request. Another transmission needs its own reservation. On resume the journal restores those charges and checks its committed head. This is why successful-trial efficiency alone cannot account for total spend.

## Why stop replay on a different directory listing?

Replay validates recorded requests, replies, and tool results in order. A different listing can change the next prompt. Using the recorded answer for that new prompt would obscure the first divergence. In the original B1 audit, six runs stopped on the result digest of `ls -la`. The archive contained hashes, so it could identify the step but could not identify the field that changed.

Regrading is a narrower check. It puts the final files into fresh graders without simulating the agent's decisions. It can confirm correctness even when a full trajectory cannot be reproduced.

## Where does grading trust end?

The workspace and grader run separately. Only declared files cross the collection boundary. The [grader](../harness/scorers/coding.py) starts with trusted starter files, overlays submitted code, adds grading tests, and checks the returned test inventory against a reference control.

The grader imports the submitted Python in the same interpreter as pytest. That code can affect interpreter state and reporting, so a matching inventory alone cannot prove the checks ran honestly. The container limits exposure to the host. Use this design for reviewed workloads. For adversarial evaluations, move verdict computation outside the submission process and check a bounded protocol from an independent process.
