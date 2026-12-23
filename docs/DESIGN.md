# Design

How the agent is put together, and why. Results are in the [README](../README.md); the reasons behind single
choices are in the [decision records](decisions/).

## Goal

When an alert fires, find the root cause, propose one safe fix, and let a person decide. Success is measured on
injected faults whose right answer is known, not on how convincing the explanation sounds.

Not goals: fixing things without a person, replacing the alert rules, or learning from production data. The shop
is a simulator, and nothing here has run on real incidents.

## The path of an incident

```mermaid
sequenceDiagram
    participant P as Person (dashboard)
    participant A as Incident API
    participant G as Agent (LLM, rules or ML)
    participant E as Evidence gate
    participant S as Shop

    P->>A: POST /api/incidents
    A-->>P: 202, investigating
    A->>G: alert text only
    G->>S: read health, metrics, logs, deploys
    G->>E: propose restart users
    E->>S: read again, without the model
    alt a reading supports the fix
        E-->>A: awaiting approval
    else no reading supports it
        E-->>G: refused, here is what the telemetry shows
    end
    P->>A: approve
    A->>E: does the telemetry still support it?
    E-->>A: yes
    A->>S: restart, then check it recovered
    A-->>P: resolved
```

## Who is trusted with what

| part | may do | may not do |
|---|---|---|
| agent (any kind) | read, propose | run a fix, see the injected faults |
| evidence gate | refuse a fix, question "nothing is wrong" | choose or run a fix |
| person with the approver token | open incidents, approve, reject | run a fix the telemetry no longer supports |
| incident API | restart, roll back (ops token) | inject faults (needs the admin token) |
| eval runner | inject faults, check they cleared | help the agent |

Log text is treated as hostile: customers influence what gets logged. It can inform the agent, but it cannot
unlock a restart or rollback.

## When parts fail

| failure | what happens |
|---|---|
| model API down | the incident ends as `failed` with the error; nothing was changed |
| metrics unreadable | restarts and rollbacks are refused, unless a health check shows the service is down; escalating still works |
| ML model service down | the hybrid router uses the LLM agent |
| two people approve at once | the database accepts one decision, the other gets a 409 |
| approval comes after the service recovered | the gate reads again and the fix is not run (`outdated`) |
| the API restarts mid-investigation | the incident is marked `failed`; incidents awaiting approval are kept |

## Limits

- One API process. The worker threads live inside it, so running two copies needs a shared queue and database.
- One shared approver token. The name on a decision is what the person typed, not a verified identity.
- The API container mounts the Docker socket to restart containers, which is root on that host. The Kubernetes
  backend is the safer one: its account can only get and patch three Deployments.
- The gate's limits (0.15 CPU cores, 150 MB, ...) fit this shop at its test load. A real system needs limits per
  service, learned from its own history.
