flaky. The test sleeps a fixed 50 ms and then reads the token; the interleaved timestamps show the main thread read it (11.256) before the refresh worker wrote the new one (11.311), a timing race.
history.json confirms intermittency: 3 failures in the last 10 runs of the same test, the other 7 passed. No code or test logic error is visible.
