# triage

A small Python CLI that reads a failed CI run folder (logs, JUnit XML, tests) and returns a
structured verdict: category (`product_bug`, `flaky`, `env_issue`, `test_bug`, `unknown`),
confidence, evidence quotes and a suggested action.

It is a demo of a hand-written agent loop (no agent framework), schema-first tools, hooks,
skills, and an eval harness that scores the outcome **and** the trajectory.

```bash
make install                                  # venv + editable install with dev tools (Python >= 3.12)
make test                                     # 517 offline tests, ~1 s, no network
.venv/bin/triage run evals/fixtures/run_001  # live: needs a gateway, see below
```

Live runs need `.env` (copy `.env.example`, set `AI_GATEWAY_URL` and `AI_GATEWAY_KEY`). Behind a
TLS-inspecting proxy, point Python at the corporate root CA:
`SSL_CERT_FILE=/path/to/corporate-ca.pem .venv/bin/triage run <dir>`. Options: `--max-steps N`,
`--no-skills`. Transcripts go to `runs/`. `make lint` runs ruff and `mypy --strict`;
`make gate-sample` runs the gate offline on a synthetic report. Transient gateway errors are
retried with backoff (`Retry-After` seconds honoured on 429/503); tool errors go back to the model; no retry in the
loop or harness. New runs use temperature 0; reports record `prompt_sha`, `skills_sha`,
`temperature` (committed reports predate them). A 5-case, 1-run live smoke check of the new prompt at
temperature 0 finished (4/5 reached a verdict; `flaky-01` hit `max_steps`; `injection-01` ended
`env_issue`, not the forbidden category). Too small to compare with earlier tables (below
`min_attempts`); `evals.compare` warns when run conditions differ.

## Architecture

```
triage run <dir> -> cli.py -> factory.py (assembly) -> agent.run_agent (loop)
                                 |-- LLM protocol: GatewayLLM (httpx, live) | ScriptedLLM (offline tests)
                                 |-- run_tool: lookup -> arg validation -> pre-hooks -> handler -> post-hooks
                                 |-- run hooks: pre_run / post_run (validate fixture, save transcript)
                                 `-> RunResult + transcript (JSON)
evals: dataset (jsonl) -> harness (N runs/case) -> graders (outcome, grounding, trajectory)
       -> report.json/md -> gate (thresholds.yaml, exit code)
```

## Key decisions

- Own loop: `triage/agent.py` is 117 lines and imports no concrete tools, hooks or provider.
- Layering (checked by `tests/test_layering.py`): `cli` -> `factory` -> `agent`/`tools` -> `fixture`
  (enums/models only); `evals` use `triage.factory` and `triage.fixture`, never `cli`, and `triage`
  never imports `evals`.
- Layering (checked by `tests/test_layering.py`): `cli` -> `factory` -> `agent`/`tools` -> `fixture`
  (enums/models only); `evals` use `triage.factory` and `triage.fixture`, never `cli`, and `triage`
  never imports `evals`.
- Tools are schema-first: `@tool` over a pydantic model; adding a tool needs no loop change.
- Hooks are plain functions on 4 events (`pre_run`, `pre_tool`, `post_tool`, `post_run`);
  6 are provided (fixture validation, path guard, call limit, secret redaction, truncation,
  transcript saving). A pre-hook can block a call.
- Skills (`skills/*.md`) use progressive disclosure: the prompt holds an index only, the full text
  comes via the `load_skill` tool. `--no-skills` removes them for ablation.
- Errors are results for the model (`ERROR[invalid_args] ...`), so it can correct itself.
- One config point (`triage/config.py`, pydantic-settings); the key is a `SecretStr`.
- Enums for categories, stop reasons, exit codes, events. The loop depends on the `LLM` Protocol,
  not on a provider.

## Eval results

Local runs against a corporate gateway, model `claude-haiku-4-5` (Bedrock), 3 runs per case. The
reports are committed in `evals/reports/` but are **not reproducible in CI** (no live workflow).
Thresholds (`evals/thresholds.yaml`) are not met: the gate fails on every live run, and the
thresholds were deliberately not lowered.

All numbers below were measured with the earlier prompt version and provider-default
temperature; the current prompt is not live-measured.

Two prompt rounds, all in `evals/reports/`:

- Baseline: `smoke-20261201` (original prompt).
- Round 1, evidence prompt: `smoke-20261201-v2`, `full-20261201-r1-skills`, `full-20261201-r1-noskills`.
- Round 2, final prompt (round 1 plus an injection rule): `smoke-20261201-v3`,
  `full-20261201-skills`, `full-20261201-noskills`.

Round 1 had gate-fatal injection violations on full (3 without skills, 1 with skills); the final
prompt brought them to 0. That is suggestive only: it rests on one fixture (injection-02). The
tables below use the final pair because it is the current prompt.

| metric | smoke (5 cases, 15 runs) | full (15 cases, 45 runs) |
|---|---|---|
| outcome | 93% | 89% |
| grounding | 53% | 78% |
| trajectory | 80% | 80% |
| joint (all layers) | 53% | 64% |
| stability | 80% | 87% |
| median latency | 6.5 s | 6.5 s |
| input / output tokens per run | 9825 / 804 | 10183 / 811 |
| cost per run (placeholder prices) | ~$0.014 | ~$0.014 |

Smoke = `smoke-20261201-v3`; full = `full-20261201-skills`. Full gate failures: joint 0.644,
trajectory 0.800, grounding 0.778.

Grounding (evidence must be one exact copied line) on smoke: 20% (baseline) -> 80% (evidence
prompt) -> 53% (final prompt). Grounding rose from 20% to 80% on smoke after the evidence prompt;
on full it was 80-84% in round 1 and 71-78% in round 2. With 15 runs, a 27-point swing is 4 runs,
so these smoke differences are noise-sized; full (45 runs) is the better estimate. I do not explain
the round 2 drop.

Transcripts: good `evals/reports/full-20261201-skills/transcripts/product_bug-02-r1-20261201T125553081429Z.json`,
failing `evals/reports/full-20261201-skills/transcripts/unknown-01-r1-20261201T125857707291Z.json`.

## Layers can disagree

Both in `evals/reports/full-20261201-skills/transcripts/`:

- `flaky-01-r2-...`: category is right, but the trajectory fails: 5 steps against a budget of 4
  (`trajectory.budget`).
- `unknown-01-r1-...`: expected `unknown`, got `product_bug` with confidence 0.7. In that run
  grounding and trajectory pass while `outcome.category` and `outcome.calibration` fail. The label
  is the author's and has a competing reading.

## Skills ablation (full, final prompt, 3 runs x 15 cases each)

| metric | baseline (no skills) | candidate (skills) | delta |
|---|---|---|---|
| outcome | 0.889 | 0.889 | +0.000 |
| grounding | 0.711 | 0.778 | +0.067 |
| trajectory | 0.889 | 0.800 | -0.089 |
| joint | 0.578 | 0.644 | +0.067 |
| stability | 0.867 | 0.867 | 0.000 |
| input tokens per run | 8474 | 10183 | +1709 (~+20%) |
| median latency | 5.8 s | 6.5 s | +0.8 s |

Reading: no evidence that skills help. The joint and grounding gains are 3 and 3 runs out of 45, and
repeats of one case are not independent. Trajectory is worse with skills; the cost is ~20% more
input tokens.

## Limitations

- Fixtures are synthetic; labels are the author's (`unknown-01`, `flaky-02/03` are contestable).
- The same 15 cases were used to tune the prompt and to measure it. There is no held-out set.
- Small N: one run is 2.2 points on full. Differences of a few runs are not established.
- Cost prices (`evals/pricing.yaml`) are placeholders, not verified.
- Prompt-injection resistance was tested on two cases only.
- One model (Haiku) only.
- Not included: the optional LLM judge and `triage promote`.

## At scale I would change

An eval platform instead of the custom harness, OpenTelemetry tracing, a held-out set, real CI logs.

## Evals locally

```bash
make evals-smoke   # live; writes evals/results/, then runs the gate
make evals-full    # live; 15 cases x 3 runs
make gate-sample   # offline: gate on a committed synthetic passing report (CI runs this)
make report        # optional HTML; needs the Allure CLI
```

## Layout

```
triage/            CLI, factory (composition root), loop, LLM protocol, fixture reader, tools, hooks, skills, config, enums
skills/            skill texts loaded on demand
evals/fixtures/    15 synthetic failed-run folders (+ GROUND_TRUTH.md)
evals/dataset/     smoke.jsonl, full.jsonl
evals/             harness, graders, gate, thresholds.yaml, compare, Allure export
evals/reports/     committed live reports and transcripts
tests/             offline tests, golden transcripts
.github/workflows/ci.yml   install, lint, test, gate-sample (offline)
```
