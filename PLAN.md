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
- Not yet run or tested.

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

## Remaining work
1. Run the services locally and smoke-test every fault.
2. Agent (`agent/sre_agent/`): tool layer (metrics by scraping /metrics twice for rates, or PromQL when Prometheus is present),
   LLM providers (AWS Bedrock Converse tool use; OpenAI-compatible for NVIDIA build.nvidia.com), tool-calling loop with step limit,
   JSON trace per run, rule-based baseline agent using the same tools.
3. Eval (`eval/`): scenario YAMLs (aim 50+), async load generator, runner (reset -> warm traffic -> inject -> traffic -> agent -> grade -> cleanup),
   grader (root-cause service + fault type + action), markdown/JSON report in `results/`. Compare LLM agent vs baseline.
4. Infra: Dockerfiles, docker-compose (postgres, 3 services, prometheus, grafana with provisioned dashboard, k6 profile, agent profile),
   `load/k6.js`, GitHub Actions (pytest, eval subset with baseline agent, compose build).
5. Phase 2: rewrite orders in Java (Spring Boot + Micrometer) on a machine that can reach Maven Central.
6. README with architecture diagram, results table, and how to run.

## Constraints from the first build environment
Docker Hub and Maven Central were blocked there, so services were tested as local processes and the Java service was deferred.
No LLM API key there either; the baseline agent and a fake LLM keep evals and tests runnable without one.
