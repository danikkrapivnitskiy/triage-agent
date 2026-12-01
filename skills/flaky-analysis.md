---
name: flaky-analysis
description: Decide flaky vs product_bug from repeatability, history and timing evidence
---
# Flaky vs product bug

1. Start with the failure history of the test:
   - History shows failures in some recent runs but not all: flaky sign.
   - History shows failures in every recent run: not flaky.
   - No history: this signal is missing; it is not evidence either way.
2. Look in the log for nondeterminism, and quote it:
   - fixed `sleep` or short wait followed by a missing element or state;
   - ordering or shared state: test passes alone, fails after another test;
   - concurrency: race, deadlock, "already in use", "stale element";
   - result differs on retry within the same log.
3. Look in the log for determinism, and quote it:
   - same assertion mismatch with concrete wrong values (`expected 200, got 500`);
   - exception with a stack trace in product code (not in the test file).
   Deterministic wrong values point to `product_bug`, even if the test is slow.
4. When the log does not show it, check whether the test source shows a wait or
   ordering assumption.
5. Do not call a test `flaky` without a quote from the log or a failure history
   with both passes and failures. One failure with no history and no race sign is not flaky.
6. Do not call it `product_bug` from the test name or a single timeout.
   Quote the wrong value or the failing product stack frame.
7. If signals conflict (random and deterministic), prefer `unknown` and say
   which evidence is missing.
