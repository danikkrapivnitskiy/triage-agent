flaky. The test waits for a frame with a hard 200 ms timeout while the frame arrives at 241 ms (broker ack 38 ms plus delivery jitter); history.json shows 4 failures in the last 10 runs of this test and all passes for its siblings.
Distractor: a timeout looks like an environment problem, but the runner is healthy (low load, broker reachable, rtt 2 ms), and the code and assertions are correct.
