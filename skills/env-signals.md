---
name: env-signals
description: Spot environment problems - DNS, disk, permissions, image or tool versions
---
# Environment signals

Treat `env_issue` as a claim that needs a quoted infrastructure symptom.

1. DNS and network: "Name or service not known", "Temporary failure in name
   resolution", "getaddrinfo", "connection refused", "no route to host",
   registry or package index unreachable.
2. Disk and memory: "No space left on device", "ENOSPC", "OOMKilled",
   "Killed" with exit code 137, "Cannot allocate memory".
3. Permissions: "Permission denied", "EACCES", read-only file system,
   cannot write to cache or workspace directory.
4. Image and version drift: the log shows a different runtime, library or
   browser version than expected ("requires Python >= X", "unsupported
   engine", "module has no attribute" right after a version bump, a
   changed base image tag such as `latest`).
5. Missing configuration: unset variable, absent credential, missing
   tool binary ("command not found") in the runner.
6. Scope check: environment causes hit many tests at once. If only one test
   fails and others in the run pass, look for a test or product cause first.
7. Distinguish the cause from a symptom: a timeout or a 500 can result
   from any of the above. Look for the earlier line that explains it.
8. Do not call `env_issue` without a quote from the log naming the
   resource (host, path, version, limit). Do not infer it from the test name.
9. A failing assertion with concrete wrong values is not an environment
   signal, even if the run was on a new image.
10. Prefer a product stack trace unless the environment error explains it. If the
    two conflict, answer `unknown`.
