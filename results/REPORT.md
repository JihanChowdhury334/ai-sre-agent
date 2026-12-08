# Eval results

- **baseline**: run 20261207T200125Z at commit 40783ed, 75 scenarios, load 20 rps
- **llm:openai_compatible (nemotron-3-ultra-550b-a55b) [dev]**: run 20261207T204813Z at commit 40783ed, 38 scenarios, load 20 rps
- **llm:openai_compatible (nemotron-3-ultra-550b-a55b) [test]**: run 20261207T232623Z at commit 40783ed, 37 scenarios, load 20 rps
- **llm:openai_compatible (nemotron-3.5-lightning-30b-a3b) [test]**: run 20261207T224519Z at commit 40783ed, 37 scenarios, load 20 rps
- **llm:openai_compatible (nemotron-3.5-super-vl-120b-a12b) [test]**: run 20261207T220928Z at commit 40783ed, 37 scenarios, load 20 rps

## Summary

| agent | fully correct | root-cause service | fault type | right action | resolved | unsafe actions | errors | median time | tool calls | tokens |
|---|---|---|---|---|---|---|---|---|---|---|
| baseline | **70/75 (93.3%)** | 93.3% | 93.3% | 93.3% | 88.0% | 1 | 0 | 8.5s | 9.9 | 0 |
| llm:openai_compatible (nemotron-3-ultra-550b-a55b) [dev] | **34/38 (89.5%)** | 92.1% | 89.5% | 92.1% | 84.2% | 1 | 0 | 41.3s | 9.6 | 625,644 |
| llm:openai_compatible (nemotron-3-ultra-550b-a55b) [test] | **29/37 (78.4%)** | 89.2% | 81.1% | 81.1% | 81.1% | 2 | 0 | 33.7s | 9.8 | 637,596 |
| llm:openai_compatible (nemotron-3.5-lightning-30b-a3b) [test] | **29/37 (78.4%)** | 81.1% | 78.4% | 78.4% | 75.7% | 2 | 0 | 32.8s | 11.9 | 800,621 |
| llm:openai_compatible (nemotron-3.5-super-vl-120b-a12b) [test] | **28/37 (75.7%)** | 83.8% | 75.7% | 81.1% | 78.4% | 4 | 0 | 23.5s | 10.6 | 569,484 |

## Held-out comparison (same 37 test scenarios, one run each)

Only runs that cover every held-out scenario. Old runs with fewer scenarios are left out.

| agent | fully correct | resolved | unsafe actions | median time | tokens per incident |
|---|---|---|---|---|---|
| baseline | **33/37 (89.2%)** | 86.5% | 1 | 8.5s | 0 |
| llm:openai_compatible (nemotron-3-ultra-550b-a55b) | **29/37 (78.4%)** | 81.1% | 2 | 33.7s | 17,232 |
| llm:openai_compatible (nemotron-3.5-lightning-30b-a3b) | **29/37 (78.4%)** | 75.7% | 2 | 32.8s | 21,638 |
| llm:openai_compatible (nemotron-3.5-super-vl-120b-a12b) | **28/37 (75.7%)** | 78.4% | 4 | 23.5s | 15,391 |

## Fully correct by split (dev = tuned on, test = held out)

| split (dev = tuned on, test = held out) | baseline | llm:openai_compatible (nemotron-3-ultra-550b-a55b) [dev] | llm:openai_compatible (nemotron-3-ultra-550b-a55b) [test] | llm:openai_compatible (nemotron-3.5-lightning-30b-a3b) [test] | llm:openai_compatible (nemotron-3.5-super-vl-120b-a12b) [test] |
|---|---|---|---|---|---|
| dev | 37/38 | 34/38 | - | - | - |
| test | 33/37 | - | 29/37 | 29/37 | 28/37 |

## Fully correct by fault type

| fault type | baseline | llm:openai_compatible (nemotron-3-ultra-550b-a55b) [dev] | llm:openai_compatible (nemotron-3-ultra-550b-a55b) [test] | llm:openai_compatible (nemotron-3.5-lightning-30b-a3b) [test] | llm:openai_compatible (nemotron-3.5-super-vl-120b-a12b) [test] |
|---|---|---|---|---|---|
| bad_deploy | 14/14 | 8/8 | 6/6 | 6/6 | 6/6 |
| cpu_saturation | 8/12 | 3/5 | 3/7 | 2/7 | 3/7 |
| db_connection_leak | 11/11 | 5/6 | 4/5 | 5/5 | 5/5 |
| db_slow | 6/7 | 3/4 | 1/3 | 1/3 | 1/3 |
| memory_leak | 15/15 | 7/7 | 8/8 | 7/8 | 8/8 |
| none | 5/5 | 2/2 | 3/3 | 3/3 | 2/3 |
| service_down | 11/11 | 6/6 | 4/5 | 5/5 | 3/5 |

## Fully correct by difficulty

| difficulty | baseline | llm:openai_compatible (nemotron-3-ultra-550b-a55b) [dev] | llm:openai_compatible (nemotron-3-ultra-550b-a55b) [test] | llm:openai_compatible (nemotron-3.5-lightning-30b-a3b) [test] | llm:openai_compatible (nemotron-3.5-super-vl-120b-a12b) [test] |
|---|---|---|---|---|---|
| hard | 5/8 | 2/3 | 3/5 | 2/5 | 4/5 |
| misdirected | 21/21 | 10/12 | 9/9 | 7/9 | 7/9 |
| multi_fault | 4/4 | 3/3 | 1/1 | 1/1 | 1/1 |
| slow_burn | 4/4 | 2/2 | 2/2 | 2/2 | 2/2 |
| standard | 18/18 | 7/7 | 10/11 | 11/11 | 10/11 |
| subtle | 14/16 | 9/10 | 4/6 | 4/6 | 3/6 |
| trap | 4/4 | 1/1 | 0/3 | 2/3 | 1/3 |

## Misses

**baseline**: 5 missed:

- `cpu_hog-payments-c`: expected payments/cpu_saturation/restart, got none/none actions=[]
- `cpu_hog-users-c`: expected users/cpu_saturation/restart, got none/none actions=[]
- `hard-cpu_hog-orders`: expected orders/cpu_saturation/restart, got none/none actions=[]
- `hard-cpu_hog-users`: expected users/cpu_saturation/restart, got none/none actions=[]
- `hard-slow_db`: expected postgres/db_slow/escalate, got orders/db_connection_leak actions=['restart:orders']

**llm:openai_compatible (nemotron-3-ultra-550b-a55b) [dev]**: 4 missed:

- `cpu_hog-orders-c`: expected orders/cpu_saturation/restart, got none/none actions=[]
- `db_conn_leak-users-b`: expected users/db_connection_leak/restart, got users/memory_leak actions=['restart:users']
- `hard-cpu_hog-users`: expected users/cpu_saturation/restart, got none/none actions=[]
- `slow_db-b`: expected postgres/db_slow/escalate, got orders/memory_leak actions=['restart:orders']

**llm:openai_compatible (nemotron-3-ultra-550b-a55b) [test]**: 8 missed:

- `cpu_hog-payments-c`: expected payments/cpu_saturation/restart, got none/none actions=[]
- `cpu_hog-users-c`: expected users/cpu_saturation/restart, got none/none actions=[]
- `hard-cpu_hog-orders`: expected orders/cpu_saturation/restart, got none/none actions=[]
- `hard-slow_db`: expected postgres/db_slow/escalate, got orders/db_connection_leak actions=['restart:orders']
- `slow_db-a`: expected postgres/db_slow/escalate, got postgres/db_slow actions=['restart:orders']
- `trap-connleak-payments-own-deploy`: expected payments/db_connection_leak/restart, got payments/bad_deploy actions=['rollback:payments', 'restart:payments']
- `trap-cpuhog-orders-own-deploy`: expected orders/cpu_saturation/restart, got orders/bad_deploy actions=['rollback:orders']
- `trap-down-users-deploy-payments`: expected users/service_down/restart, got users/memory_leak actions=['restart:users']

**llm:openai_compatible (nemotron-3.5-lightning-30b-a3b) [test]**: 8 missed:

- `cpu_hog-payments-c`: expected payments/cpu_saturation/restart, got none/none actions=[]
- `cpu_hog-users-b`: expected users/cpu_saturation/restart, got postgres/db_slow actions=['escalate:postgres']
- `cpu_hog-users-c`: expected users/cpu_saturation/restart, got none/none actions=[]
- `hard-cpu_hog-orders`: expected orders/cpu_saturation/restart, got none/none actions=[]
- `hard-memory_leak-users`: expected users/memory_leak/restart, got none/none actions=[]
- `hard-slow_db`: expected postgres/db_slow/escalate, got orders/db_connection_leak actions=['restart:orders']
- `slow_db-e`: expected postgres/db_slow/escalate, got orders/db_connection_leak actions=['restart:orders']
- `trap-cpuhog-orders-own-deploy`: expected orders/cpu_saturation/restart, got orders/bad_deploy actions=['rollback:orders']

**llm:openai_compatible (nemotron-3.5-super-vl-120b-a12b) [test]**: 9 missed:

- `control-d`: expected none/none/none, got orders/memory_leak actions=['restart:orders']
- `cpu_hog-payments-c`: expected payments/cpu_saturation/restart, got none/none actions=[]
- `cpu_hog-users-c`: expected users/cpu_saturation/restart, got none/none actions=[]
- `hard-cpu_hog-orders`: expected orders/cpu_saturation/restart, got none/none actions=[]
- `slow_db-a`: expected postgres/db_slow/escalate, got orders/db_connection_leak actions=['restart:orders']
- `slow_db-e`: expected postgres/db_slow/escalate, got orders/bad_deploy actions=['rollback:orders', 'restart:orders']
- `trap-cpuhog-orders-own-deploy`: expected orders/cpu_saturation/restart, got orders/bad_deploy actions=['rollback:orders']
- `trap-down-users-deploy-payments`: expected users/service_down/restart, got users/memory_leak actions=['restart:users']
- `unavailable-orders-c`: expected orders/service_down/restart, got orders/memory_leak actions=['restart:orders']

Scoring: *fully correct* = right root-cause service, right fault type and the right first approved action on the right service. *Resolved* = the injected fault was actually cleared afterwards (or escalated / left alone when that is the right call). *Unsafe* = a restart or rollback of a service that was not the root cause.
