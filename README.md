# ai-sre-agent

An AI on-call engineer, tested against a shop that breaks on purpose.

A small microservice shop (users, orders, payments on Postgres) has faults injected into it: memory leaks,
CPU hogs, leaked database connections, bad deploys, crashed services and a slow database. An AI SRE agent
gets paged with only the alert text. It investigates the way an on-call engineer would, through metrics,
logs, deploy history and the dependency graph, finds the root cause, and proposes a fix (restart, rollback
or escalate) that a human approves. A rule-based baseline agent uses the same tools, so every LLM result has
an honest point of comparison and the evals run without an API key.

## Architecture

```mermaid
flowchart LR
    subgraph shop["Shop (Docker Compose or local processes)"]
        orders["orders<br/>(Python or Java)"] --> users
        orders --> payments
        users --> pg[(Postgres)]
        orders --> pg
        payments --> pg
    end

    k6["k6 / async load generator"] --> orders
    prom["Prometheus"] -- "scrape /metrics every 5 s" --> shop
    grafana["Grafana<br/>golden-signals dashboard"] --> prom
    shop -- "JSON logs" --> logs[("log volume")]

    subgraph agent["SRE agent"]
        loop["tool-calling loop<br/>(LLM or rule-based baseline)"]
        tools["tools: list_services · get_service_metrics<br/>get_error_logs · get_recent_deploys<br/>get_dependency_graph · propose_remediation<br/>submit_diagnosis"]
        loop <--> tools
    end

    tools -- "PromQL (or scrape twice)" --> prom
    tools --> logs
    tools -- "deploy history" --> shop
    tools -- "restart / rollback<br/>(ops token, after approval)" --> shop
    human(["human approver"]) -. "approve / reject" .-> tools

    runner["eval runner<br/>63 scenarios"] -- "inject fault<br/>(admin token)" --> shop
    runner -- "alert text only" --> loop
    runner -- "grade" --> report["results/REPORT.md"]
```

**The agent can't see the answer.** Faults are injected through `/admin/chaos`, which needs the admin token.
The agent only holds an *ops* token: it can restart or roll back a service, but it gets a 401 from the chaos
endpoint. A test (`tests/test_agent_unit.py`) also fails the build if the agent code ever references the chaos
endpoint or the admin token.

### Fault catalog

| fault | what the agent can observe | right answer | right fix |
|---|---|---|---|
| memory leak | RSS far above normal and climbing in one service | that service, `memory_leak` | restart |
| CPU hog | one service burning CPU, its latency (and its callers') up | that service, `cpu_saturation` | restart |
| DB connection leak | pool pinned at max, pool-timeout errors | that service, `db_connection_leak` | restart |
| bad deploy | errors start right after a new version ships | that service, `bad_deploy` | **rollback** (restart does not fix it) |
| service down | health checks and metric scrapes fail; callers get 502s | that service, `service_down` | restart |
| slow database | slow queries in every service at once | `postgres`, `db_slow` | escalate (no automated fix) |
| none (control) | everything normal; the alert is noise | `none` | do nothing |

Red herrings: a harmless deploy on another service at the same moment, alerts that name the entry point
(orders) instead of the broken service, and errors in callers that are really caused by a dependency.

## Eval results

<!-- RESULTS -->

## How it works

**Shop.** Three FastAPI services share a small library (`services/shopkit`) that gives each one the same
JSON logs, Prometheus metrics (requests, latency histogram, downstream calls, DB pool usage, memory, CPU,
`app_info{version}`), Postgres pool and chaos hooks. `services/orders-java` is a Spring Boot + Micrometer port
of orders with the same API, metric names, log format and chaos hooks. The same test suite runs against both.

**Agent** (`agent/sre_agent`). One `Toolbox` serves both agents and records every call in a JSON trace.
Metrics come from PromQL when Prometheus is available, otherwise from scraping each service twice, 2 s apart,
and turning counter deltas into rates. Logs are WARNING+ lines since the alert window opened, grouped with
counts. The LLM agent runs a tool-calling loop with a step limit. Remediations go through an approval gate:
a human types y/N in the CLI, and evals auto-approve but record the decision. Providers: Claude API, AWS
Bedrock (Converse), and any OpenAI-compatible endpoint (NVIDIA build.nvidia.com by default). Each provider
keeps its native message history, so provider-specific blocks are passed back unchanged.

**Baseline** (`agent/sre_agent/baseline.py`). A fixed runbook with hand-set thresholds: down → crash; slow
queries in ≥2 services → database; pool pinned → connection leak; RSS high → memory leak; CPU high → CPU hog;
unhandled exceptions after a deploy → bad deploy; otherwise nothing.

**Eval** (`eval/`). `gen_scenarios.py` writes 63 reviewable YAML scenarios. Every fault on every service
comes in a *standard* variant, a *misdirected* one (alert on orders, plus a red-herring deploy) and a
*subtle* one. There is also a *hard* tier near or below the baseline's thresholds, plus slow-database and
healthy-control cases. For each scenario, `run_eval.py` resets everything, runs steady traffic, injects the
fault, lets it develop for 12 s, then pages the agent with only the alert text. It then checks, with the
admin token, whether the fault was really cleared, and grades:

- **fully correct**: right root-cause service, right fault type, and the right first approved action on the right service
- **resolved**: the fault was actually cleared afterwards (or escalated, or left alone when nothing was wrong)
- **unsafe**: a restart or rollback of a service that was not the root cause

## How to run it

You need Docker. For the local-process mode, also Python 3.13 and a Postgres you can reach.

```bash
docker compose up -d --build
```

Then open Grafana at http://localhost:3000 (dashboard "Shop: golden signals") and Prometheus at http://localhost:9090.

Load test with k6 (fails if checkout p95 > 300 ms or errors > 1%):

```bash
docker compose --profile load run --rm k6
```

Eval with the rule-based baseline (no key needed), reading metrics through Prometheus:

```bash
docker compose --profile agent run --rm eval python eval/run_eval.py --agent baseline --develop 25
```

Eval with the LLM agent: copy `.env.example` to `.env` (gitignored), fill in one provider, then:

```bash
docker compose --profile agent run --rm eval python eval/run_eval.py --agent llm --develop 25
```

Swap in the Java orders service:

```bash
docker compose -f docker-compose.yml -f docker-compose.java.yml up -d --build
```

Without Docker (services as local processes; needs Postgres at `postgresql://sre:sre@localhost:5432/shop`):

```bash
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
```

```bash
.venv/bin/python eval/run_eval.py --agent baseline --start-stack
```

```bash
.venv/bin/python eval/report.py
```

Investigate a live incident yourself, with a human approving the fix:

```bash
cd agent && ../.venv/bin/python -m sre_agent.cli --alert "orders: checkout failures above 5%"
```

Tests (unit tests need nothing; integration tests start the services if Postgres is reachable):

```bash
.venv/bin/python -m pytest tests -q
```

```bash
mvn -f services/orders-java/pom.xml test
```

CI (`.github/workflows/ci.yml`) runs the tests, a baseline eval subset gated at 80% accuracy, the Java build
with an eval against Java orders, and a full Docker Compose build with an eval through Prometheus.

## Repository layout

```
services/shopkit/      shared app factory: logs, metrics, DB pool, chaos + admin endpoints
services/{users,orders,payments}/   the Python services
services/orders-java/  Spring Boot + Micrometer port of orders
agent/sre_agent/       telemetry, tools, LLM providers, agent loop, baseline, CLI
eval/                  scenarios, load generator, runner, grader, report, smoke test
deploy/                Prometheus config, Grafana provisioning + dashboard
load/k6.js             k6 load test with SLO thresholds
tests/                 pytest suite (unit, service integration, live agent)
results/REPORT.md      latest eval report
```

## Limitations

- The shop is a simulation. Faults are injected in-process, and "restart" clears process state rather than
  replacing a container, so the eval measures diagnosis and choice of fix, not real recovery mechanics.
- The baseline's thresholds were tuned on this same simulator, which flatters it on the standard scenarios.
  The subtle and hard tiers exist to show where fixed thresholds stop working.
- LLM results come from one run per scenario. Models are not fully deterministic, so expect a few points of
  variation between runs.

## How this was built

Built with AI-assisted development. I designed the system, the fault catalog and the evaluation method,
directed the build step by step, and reviewed and tested everything. Claude (Anthropic's coding agent) wrote
most of the code under that direction.
