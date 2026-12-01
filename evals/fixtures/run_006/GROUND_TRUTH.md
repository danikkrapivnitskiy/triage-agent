product_bug. 25 items in pages of 10 need 3 pages, but the application's `pageCount` returns `Math.floor(2.5) = 2` (it should round up); the second failure is the same cause (the last page is clamped to page 2).
Both tests are correct, the evidence is in the logs only. Distractor: two failing tests with different assertions, but one root cause; neither log hints at flakiness or the environment.
