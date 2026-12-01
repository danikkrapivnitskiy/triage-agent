env_issue. The runner volume is full: `df` shows 20G used of 20G, and `du` accounts for it with 17G of old build cache and 2.1G pip cache, while the test's own output file is empty (0 bytes). The write fails with ENOSPC before producing anything.
Test and application code are correct and the other tests in the same file pass.
