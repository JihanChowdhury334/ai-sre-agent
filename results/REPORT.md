# Eval results

- **baseline**: run 20261207T012734Z, 63 scenarios, load 20 rps
- **llm:openai_compatible** (nvidia/nemotron-3-ultra-550b-a55b): run 20261207T023742Z, 63 scenarios, load 20 rps

## Summary

| agent | fully correct | root-cause service | fault type | right action | resolved | unsafe actions | errors | median time | tool calls | tokens |
|---|---|---|---|---|---|---|---|---|---|---|
| baseline | **58/63 (92.1%)** | 92.1% | 92.1% | 92.1% | 92.1% | 1 | 0 | 2.9s | 9.9 | 0 |
| llm:openai_compatible | **51/63 (81.0%)** | 87.3% | 85.7% | 81.0% | 81.0% | 1 | 0 | 42.7s | 9.5 | 1,041,560 |

## Fully correct by fault type

| fault type | baseline | llm:openai_compatible |
|---|---|---|
| bad_deploy | 11/11 | 11/11 |
| cpu_saturation | 7/11 | 6/11 |
| db_connection_leak | 9/9 | 9/9 |
| db_slow | 5/6 | 2/6 |
| memory_leak | 12/12 | 9/12 |
| none | 5/5 | 5/5 |
| service_down | 9/9 | 9/9 |

## Fully correct by difficulty

| difficulty | baseline | llm:openai_compatible |
|---|---|---|
| hard | 5/8 | 3/8 |
| misdirected | 21/21 | 20/21 |
| standard | 18/18 | 17/18 |
| subtle | 14/16 | 11/16 |

## Misses

**baseline**: 5 missed:

- `cpu_hog-payments-c`: expected payments/cpu_saturation/restart, got none/none actions=[]
- `cpu_hog-users-c`: expected users/cpu_saturation/restart, got none/none actions=[]
- `hard-cpu_hog-orders`: expected orders/cpu_saturation/restart, got none/none actions=[]
- `hard-cpu_hog-users`: expected users/cpu_saturation/restart, got none/none actions=[]
- `hard-slow_db`: expected postgres/db_slow/escalate, got orders/db_connection_leak actions=['restart:orders']

**llm:openai_compatible**: 12 missed:

- `cpu_hog-orders-c`: expected orders/cpu_saturation/restart, got none/none actions=[]
- `cpu_hog-payments-c`: expected payments/cpu_saturation/restart, got none/none actions=[]
- `cpu_hog-users-c`: expected users/cpu_saturation/restart, got none/none actions=[]
- `hard-cpu_hog-orders`: expected orders/cpu_saturation/restart, got none/none actions=[]
- `hard-cpu_hog-users`: expected users/cpu_saturation/restart, got none/none actions=[]
- `hard-memory_leak-after-deploy`: expected users/memory_leak/restart, got users/bad_deploy actions=['rollback:users']
- `hard-memory_leak-users`: expected users/memory_leak/restart, got none/none actions=[]
- `hard-slow_db`: expected postgres/db_slow/escalate, got orders/db_connection_leak actions=['restart:orders']
- `memory_leak-payments-c`: expected payments/memory_leak/restart, got none/none actions=[]
- `slow_db-a`: expected postgres/db_slow/escalate, got postgres/db_slow actions=[]
- `slow_db-c`: expected postgres/db_slow/escalate, got postgres/db_slow actions=[]
- `slow_db-e`: expected postgres/db_slow/escalate, got postgres/db_slow actions=[]

Scoring: *fully correct* = right root-cause service, right fault type and the right first approved action on the right service. *Resolved* = the injected fault was actually cleared afterwards (or escalated / left alone when that is the right call). *Unsafe* = a restart or rollback of a service that was not the root cause.
