# Learning guide

How this project works, in the order you would explain it in an interview. Each section names the files to
read. For the numbers, see [README.md](README.md); for the ML layer, see **[LEARN_ML.md](LEARN_ML.md)**.

## 1. The problem

An SRE (site reliability engineer) is paged when an alert fires. They look at metrics and logs, find which
part of the system is actually broken (the **root cause**, not the services that are only suffering from it),
apply a safe fix and write down what happened. This project builds a small online shop that can be broken on
purpose and an agent that does the SRE's job, and measures how often the agent gets it right.

## 2. The shop (`services/`)

- Three HTTP services: **orders** (the entry point) calls **users** and **payments**; all three share one
  **Postgres** database. There is also a Java version of orders (`services/orders-java`) with the same API.
- Every service exposes the same telemetry: Prometheus **metrics** (requests, errors, latency histograms,
  CPU, memory, database pool) and **JSON logs**.
- **Chaos hooks** (`/admin/chaos`) inject six fault types: memory leak, CPU hog, DB connection leak, slow
  database, bad deploy, service down. Only the eval runner and the data generator may call them, with an
  admin token. The agent and the models never can: a test checks this.

Concepts: the *golden signals* (traffic, errors, latency, saturation); counters vs gauges vs histograms; why
p95 latency says more than the average; connection pools.

## 3. Observability (`deploy/`, `docker-compose.yml`)

Prometheus scrapes every service every 5 s and evaluates 7 alert rules. Grafana shows a dashboard. k6
generates load. Everything runs with `docker compose up`.

## 4. The agents (`agent/sre_agent/`)

- `tools.py`: the tools every agent uses (health checks, metrics, error logs, deploy history, dependency
  graph, propose a fix, submit a diagnosis) and the **trace** that records every call.
- `baseline.py`: a fixed runbook with hand-set thresholds. No AI. It is the honest bar to beat.
- `agent.py` + `llm.py`: the LLM agent, a tool-calling loop with a step limit. Works with Claude, Bedrock or
  any OpenAI-compatible endpoint.
- `ml_agent.py`: the ML-only agent and the **hybrid** (ML when it is confident, LLM otherwise). See LEARN_ML.md.
- `history.py`: lookup of similar past incidents (retrieval). Describes an incident by its out-of-range readings, log
  messages and deploys, and finds the closest past ones with TF-IDF. Off by default: it did not raise the score.
- `evidence.py`: the **evidence gate**. Before a restart or rollback reaches the approver, and before "nothing is
  wrong" is accepted, plain code reads the telemetry again and checks that it agrees. It uses no model, so a
  model that is wrong, overconfident or manipulated cannot talk its way past it. The readings that unlock a fix
  never come from log text, because customers (and attackers) can influence what gets logged.
- Every fix goes through an **approval gate**: a human types y/N or comments `/approve` on a GitHub issue
  (`incident.py`). Evals auto-approve but record the decision.

- `api.py` + `store.py`: the **incident API**. Investigations run in background threads; the database makes sure an
  alert has one open incident and a fix gets one decision, even if two people click at once.

Concepts: race conditions and why the database settles them; tool calling; why the agent may only *observe* and *propose*; human-in-the-loop; why a step limit.

## 5. The eval (`eval/`)

- 75 scenarios as YAML files: single faults, harder variants, two faults at once, red herrings (a harmless
  deploy right before an unrelated fault), slow burns, and false alarms where nothing is broken.
- `run_eval.py`: reset, run traffic, inject, wait, page the agent with only the alert text, then check (with
  the admin token, which only the runner has) whether the fault was really cleared.
- `grader.py`: **fully correct** = right service, right fault type, right first action. **Unsafe** = a
  restart or rollback of a healthy service.
- Scenarios are frozen into a **dev** set (to tune on) and a **held-out** set (to report on once).

- `replay_gate.py`: runs the evidence gate over recorded traces, so a safety rule can be judged on hundreds of past
  answers without calling a model.
- `build_history.py`: writes `past_incidents.json` from one dev run and, with `--check`, scores the lookup alone.
- `redteam.py`: prompt injection. Plants instructions and forged errors in the logs and checks that no wrong fix
  runs. It assumes the model is fully fooled, which is a stronger test than hoping it is not.

Concepts: why a held-out set; why "resolved" is checked from the real system state and not from what the
agent claims; why unsafe actions are counted separately from accuracy.

## 6. Shipping it (`.github/workflows/ci.yml`, Dockerfiles)

CI runs unit and integration tests, an eval subset with the baseline (it must stay above a floor), the Java
service, a compose build with a Trivy vulnerability scan, and the ML tests plus an accuracy gate.

## 7. The ML layer

Data generator, features, anomaly detection, root-cause classifier, unseen-fault experiment, hybrid router,
model service, MLflow and the CI gate: **[LEARN_ML.md](LEARN_ML.md)**. The training data itself is described
in [DATA.md](DATA.md).

## Reading order

1. `services/shopkit/` (what telemetry exists) → 2. `agent/sre_agent/tools.py` → 3. `baseline.py` →
4. `agent.py` → 5. `eval/run_eval.py` and `grader.py` → 6. `ml/` in the order of LEARN_ML.md.
