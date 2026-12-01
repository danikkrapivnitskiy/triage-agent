---
name: timeout-triage
description: Tell test timeout from service timeout from environment timeout
---
# Timeout triage

First find who timed out. Quote the line that names the waiting side.

1. Test timeout: the test's own wait expired (UI wait, polling loop, test
   framework limit such as "Test timed out after Ns").
   - The system under test was reachable and answered normally before.
   - The test source shows a short fixed timeout or a missing wait for the
     awaited condition: a too-tight limit is `test_bug`.
   - History shows the same test passing in some runs: `flaky`.
2. Service timeout: a call from the product to another service or database
   expired ("read timed out", "upstream request timeout", 504, gateway timeout).
   - The product's own handler is slow or hangs and the stack is in product
     code: `product_bug`.
   - The dependency was down or overloaded on the CI side: see `env-signals`.
3. Environment timeout: no progress at all because the runner or network was
   broken ("connection refused", "no route to host", DNS failure, runner
   lost, job cancelled by time limit while idle, resource exhaustion).
   - Several unrelated tests fail with the same cause in one run: `env_issue`.
4. Compare the recorded test durations: a duration equal to a round limit
   (30s, 60s) means a configured limit was hit, not a slow product.
5. Do not call a timeout `env_issue` without a quote of an infrastructure
   symptom. A bare "timeout" is not enough.
6. Do not call it `product_bug` unless the log shows the product code
   path that waited or the response that came too late.
7. A single timeout, no stack, no history: `unknown`.
