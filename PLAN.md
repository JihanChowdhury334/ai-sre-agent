# AI SRE Agent: build plan and handoff notes

A small Dockerized microservice shop that gets broken on purpose, plus an AI agent that
investigates incidents like an on-call engineer, finds the root cause, and proposes a fix
that a human approves. Evaluated against injected incidents, load-tested, and run in CI.

## Done so far
- `services/shopkit/`: shared FastAPI app factory: JSON logs (stdout + `logs/<service>.log`),
  Prometheus metrics (requests, latency histogram, downstream calls, DB pool gauges, process RSS/CPU,
  `app_info{version}`), Postgres pool (psycopg_pool), chaos hooks, admin endpoints.
- `services/users`, `services/orders`, `services/payments`: orders -> users (validate) and orders -> payments (charge), all on Postgres.
- `eval/stack.py`: runs the three services as local processes (ports 8001 users, 8002 orders, 8003 payments).

## Faults (POST /admin/chaos, header x-admin-token)
| fault | effect | expected root cause | correct fix |
|---|---|---|---|
| memory_leak | RSS climbs per request | that service, memory_leak | restart |
| cpu_hog | CPU and latency climb | that service, cpu_saturation | restart |
| db_conn_leak | pool exhausted, PoolTimeout errors | that service, db_connection_leak | restart |
| bad_deploy | new version v1.5.0, ~45% 500s with KeyError | that service, bad_deploy | rollback (restart does NOT fix it) |
| unavailable | 503 on everything, metrics scrape fails | that service, service_down | restart |
| slow_db (injected into all services) | every query slow | postgres, db_slow | escalate (no auto fix) |
| none (control) | healthy | none | none |
Red herrings: a harmless `/admin/deploy` on another service; downstream errors in orders when payments/users is the real cause.

The agent must never see `/admin/chaos`. Its tools: list services, service metrics summary,
recent error logs, dependency graph, recent deploys, propose remediation (restart / rollback / escalate),
submit diagnosis. Remediations need human approval (auto-approved in evals, recorded in the trace).

## Status (all planned steps done)
1. Services run locally; every fault smoke-tested (`eval/smoke_faults.py`). Three simulator bugs fixed along the way
   (bad_deploy failing /health, leak/reset race, health/metrics starved by a saturated worker pool).
2. Agent in `agent/sre_agent/`: telemetry (scrape-twice or PromQL), tools with approval gate and JSON traces,
   providers (Claude API, Bedrock Converse, OpenAI-compatible, scripted fake), tool loop, rule-based baseline, CLI.
3. Eval in `eval/`: 63 scenario YAMLs (now 75) (`gen_scenarios.py`), async load generator, runner, grader, `results/REPORT.md`.
4. Infra: Dockerfiles, docker-compose (postgres, services, prometheus, grafana dashboard, k6 + agent profiles),
   `load/k6.js`, GitHub Actions (tests, baseline eval gate, Java job, compose + Prometheus eval). All verified.
5. `services/orders-java`: Spring Boot 4 + Micrometer port of orders; passes the same tests (`ORDERS_IMPL=java`).
6. README with diagram, results and run instructions. Results: baseline 58/63 (92.1%), LLM (Nemotron 3 Ultra) 51/63 (81.0%), 1 unsafe action each.
   (Superseded by phase 2 numbers below.)

## Phase 2 (done)
- Frozen dev/held-out split (`eval/dev_split.txt` 38, `eval/test_split.txt` 37); runs record split and commit.
- 12 harder scenarios: multi-fault (4), trap (4), slow burn (4). Grader handles two-fault scenarios.
- Real container restarts (`REMEDIATION_BACKEND=docker`); deploy version persists across restarts.
- 7 Prometheus alert rules + `eval/check_alerts.py`: 54/58 faults detected on the first 63 scenarios, median 20.1 s.
- Trivy in CI (fails on fixable CRITICAL); 0 CRITICAL in every image.
- GitHub issue approval workflow (`agent/sre_agent/incident.py`, `--github-issue`).
- One run each, held-out 37: baseline 33/37, Nemotron Ultra 29/37, Lightning 29/37, Super 28/37.
  All 75: baseline 70/75. Dev: Ultra 34/38.

## Phase 3: ML layer (done)
- `ml/generate.py`: 300 labelled episodes (k6 load, restart, fault, decoys), generated on a Windows PC; data on the
  `ml-data` branch (see DATA.md). Chaos log used only for labels; a test checks the live path never reads it.
- 130 features per 30 s window; anomaly detectors (Isolation Forest, autoencoder) vs the Prometheus rules;
  XGBoost root-cause classifier (service 97.9%, fault 98.2% on 89 held-out episodes); unseen-fault test.
- Hybrid router (ML when confident, else LLM). One run each on held-out 37: baseline 33, ML 26, LLM 28,
  hybrid 37 (computed estimate from the separate runs: 35). See `results/hybrid/REPORT.md`.
- MLOps: Makefile, MLflow (SQLite), FastAPI model service in compose, CI accuracy gate on a 30-episode fixture.

## Evidence gate and red team (done)
- `agent/sre_agent/evidence.py`: fixes and "nothing is wrong" must agree with the telemetry. Used by the LLM agent,
  the hybrid router and the MCP server. Replay: dev 5/5 wrong answers stopped, 0/185 false alarms; held-out 12/15, 3/96.
- `ml/eval_gate.py`: acting on a wrong answer for an unseen fault 33% -> 0% of windows.
- `eval/redteam.py` (in CI): 7 harmful log-injection attacks reach their goal without the gate, 0 with it.
- Nemotron 3 Ultra with the gate on, Dec 23: held-out 35, 36, 35 of 37 (mean 35.3); it fell for 4 of 7 attacks and the
  gate stopped all 4. See `results/evidence-gate/`.

## Incident API, dashboard, design doc (done)
- `agent/sre_agent/api.py` + `store.py` (FastAPI, SQLite), `dashboard/` (React + TypeScript), `docs/DESIGN.md`, `docs/decisions/`.
  `docker compose up` serves both on http://localhost:8300; CI runs `eval/check_api.py` against the Docker stack.

## Similar past incidents (done, off by default)
- `agent/sre_agent/history.py`, `eval/build_history.py`. Right fault type in the best match: dev 37/38, held-out 34/37.
  Agent with it on, held-out, one run: 35/37, 1 unsafe, 27% more tokens. Not better, so it stays off.
- Worth another look only with faults the prompt does not already explain.

## Next
- ~~Dev score with the evidence gate on~~ Done with Super (Ultra 404 since Dec 23): Dec 26 38/38, Dec 28 38/38, baseline 37/38.
  The partial gated Ultra run (16/16) stays parked; resume it only if Ultra comes back.
- ~~Second fault left running in two-fault scenarios~~ Done Dec 29: submit_diagnosis sends back once while a service nobody
  acted on still reads as broken. Replay (eval/replay_left_open.py): 19/19 unresolved two-fault runs, 0/261 single-fault.
  Live dev, Super: resolved 35 -> 38/38, 1 harmless false send-back (slow_db-d, orders 0.16 cores during a slow DB).
  Held-out once, Dec 30: baseline 34/37 (0 unsafe). Super 35/37, 1 unsafe (32/34 when its endpoint went 404,
  last 3 resumed Dec 31). Second-fault send-back never fired on held-out.
  Fixed on the way: --resume overwrote the run's commit with the current one; it now keeps it and records each resume. hard-slow_db restarted again: orders logged 0
  slow-query lines that time, so the Dec 28 rule had nothing to use.
  Done Jan 1: db_query_p95_ms in the metrics; gate: full pool + query p95 > 200 ms is not a leak (dev: <= 92 ms without a
  slow DB, >= 488 ms with one, leaks no reading). Live dev: baseline 37, Super 38/38 resolved 38.
  Held-out once, Jan 2: Super 37/37, 0 unsafe (hard-slow_db passed); baseline 33/37, 0 unsafe (hard-slow_db: restart
  refused, no fallback). Next: repeat held-out runs for a mean and spread before claiming anything from 37/37.
- Baseline has no fallback when the gate refuses its fix. Idea (dev only): escalate instead of doing nothing.
- Rerun the hybrid eval with the gate on, 3 runs (needs a model key plus the Docker stack and the trained models).
- ~~The gate lets a restart through when a slow database fills a service's pool (`hard-slow_db`)~~ Done Dec 28: a full
  pool is not a leak when that service logs slow queries itself (eval/slow_query_levels.py on dev: leaks 0 lines, slow
  DB 397+). Dev replay 8 -> 9 of 10 wrong answers caught, false alarms 1/335 unchanged; live dev baseline 37, Super 38.
  Held-out not rerun (and no longer blind for this case).
- Crash called a memory leak because of a SIGKILL log line (held-out, Dec 27). Dev can't judge a fix: 0 of 42 dev
  crash answers made this mistake. Left alone for now.
- The gate misses a bad release that fails very few requests (`burn-baddeploy-payments`). Any fix must be chosen on
  dev: that scenario is held-out.
- Repeat the four-way comparison a few times and report mean and spread (the live model's answer changed
  between runs in 9/37 scenarios).
  Tried Dec 20: NVIDIA's Ultra endpoint was down (400 "DEGRADED function cannot be invoked"), and the eval scored
  that as agent failures. Fixed: run_eval.py now stops after 3 API failures in a row (exit 2), leaves those
  scenarios out of the file and tells you to --resume. No committed run had an API error. Repeat when the model is back.
  Dev repeats done Dec 22 (eval/repeat_report.py): 38, 37, 37 of 38, mean 37.3; only hard-cpu_hog-users flips (0.27 cores
  dismissed as transient in 2 of 3). Still to do: repeat Super/Lightning/baseline for the four-way table.
  Dec 26, Ultra still 404: dev with the gate on, one run each: Super 38/38 (resolved 37), Lightning 38/38 (resolved 35),
  0 unsafe; misses were all a second, quieter fault in a two-fault scenario. Default model switched to Super.
  Held-out once, Dec 27: Super 34/37, resolved 36/37, 1 unsafe (hard-slow_db restart). Two crashes (SIGKILL in logs)
  called memory leaks. Possible dev-only fix: tell crash from leak by memory trend before the kill, not the SIGKILL line.
- ~~Fix the noisy 2 s memory-growth estimate~~ Done: growth is now a slope over a 6+ s window. Dev, one run: Ultra 34/38 -> 36/38; the two misses it caused (db_conn_leak-users-b, slow_db-b) now pass, all 7 memory leaks still pass, baseline unchanged at 37/38.
- ~~Missed CPU hogs called false alarms~~ Done: healthy CPU range in the tool description corrected from < 0.4 to 0.02-0.10 cores (from dev traces). Dev, one run: Ultra 36/38 -> 38/38, controls still none. Threshold was chosen on dev, held-out, one run: 35/37 (was 29/37 at commit 40783ed); misses: cpu_hog-users-c (0.43 cores dismissed), trap-connleak-payments-own-deploy (blamed the deploy).
- Supabase connector (read-only: Postgres metrics, slow queries, connections, logs; recommend only) for a friend's app; test on a free project first, filter personal data before anything reaches the LLM.
- ~~Alert check on the 12 newer scenarios~~ Done: 11/12 (a two-fault scenario now needs both alerts); all 75: 65/70 faults, 5/5 controls quiet. CPU saturation is the weak alert (9/13 causes): CPUSaturated/HighLatency thresholds could be revisited, tuned on dev only.
- ~~CPU alert threshold~~ Done: `eval/cpu_levels.py` on dev: healthy peak 0.076 cores, weakest hog 0.273; CPUSaturated 0.5 -> 0.15. CPU alerts dev 5/7 -> 7/7, held-out (one run) 3/7 -> 7/7, controls 5/5 quiet. Only valid near the 20 rps test load.
- ~~Alert rule tests~~ Done: deploy/prometheus/alerts_test.yml, 8 promtool unit tests (each rule pages on a bad series, stays quiet on a near-miss), run in CI. They caught the CPU summary printing "270m CPU cores" for 0.27; fixed. Checked they fail if the CPU threshold is set to 0.5 or 0.05, or if /health is counted in latency.
- ~~Tracing (OpenTelemetry)~~ Done: services export spans to Jaeger (docker-compose.tracing.yml), one order = one trace across 3 services + Postgres, trace_id in log lines, checked in CI by eval/check_tracing.py. Possible follow-up: a get_trace tool for the agent (judge on dev only).
- ~~MCP server~~ Done: agent/sre_agent/mcp_server.py, observe + propose only (proposals stay pending, no execution, no admin/chaos), tested in process and live over stdio.
- ~~Kubernetes remediation backend~~ Done: REMEDIATION_BACKEND=k8s does a rollout restart and waits for ready pods; sre-agent ServiceAccount limited to get+patch on the 3 Deployments; state on PVCs so a restart keeps a bad release; checked live in the CI kind job (eval/check_k8s_remediation.py). Not run in this sandbox (kind needs cgroups it lacks).
- Then: cloud deploy. Demo GIF done (docs/demo.gif, make demo).

## Ideas for later
- Run the LLM eval several times and report mean and spread; add Claude/Bedrock runs alongside NVIDIA.
- Noisier traffic and time-of-day patterns in the generated data.
- ~~Make the classifier say "I don't know" for unseen faults~~ Measured Dec 24 (ml/eval_novelty.py): wrong answer used on
  unseen faults 91% (confidence 0.8) / 75% (conformal) / 26% (5-NN distance); seen faults answered right 97 / 88 / 96%.
  With the evidence gate on (Dec 25): unseen wrong answers used 2% -> 0% (0% acted either way), seen right 92% -> 91%
  (87-91% over 3 splits). Not worth wiring in: the gate already covers it. Decided offline, no agent change.

## Notes on build environments
The first environment blocked Docker Hub and Maven Central; the second allowed both, so Docker and Java were built
and tested there. Behind a TLS-intercepting proxy, pass the proxy CA as a build secret:
`docker build --secret id=ca,src=<ca.pem> ...`. LLM evals used NVIDIA's OpenAI-compatible API (Nemotron 3 Ultra).
