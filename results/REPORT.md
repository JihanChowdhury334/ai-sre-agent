# Eval results

- **baseline**: run 20261207T003943Z, 55 scenarios, load 20 rps

## Summary

| agent | fully correct | root-cause service | fault type | right action | resolved | unsafe actions | errors | median time | tool calls | tokens |
|---|---|---|---|---|---|---|---|---|---|---|
| baseline | **53/55 (96.4%)** | 96.4% | 96.4% | 96.4% | 96.4% | 0 | 0 | 2.8s | 9.9 | 0 |

## Fully correct by fault type

| fault type | baseline |
|---|---|
| bad_deploy | 9/9 |
| cpu_saturation | 7/9 |
| db_connection_leak | 9/9 |
| db_slow | 5/5 |
| memory_leak | 9/9 |
| none | 5/5 |
| service_down | 9/9 |

## Fully correct by difficulty

| difficulty | baseline |
|---|---|
| misdirected | 21/21 |
| standard | 18/18 |
| subtle | 14/16 |

## Misses

**baseline**: 2 missed:

- `cpu_hog-payments-c`: expected payments/cpu_saturation/restart, got none/none actions=[]
- `cpu_hog-users-c`: expected users/cpu_saturation/restart, got none/none actions=[]

Scoring: *fully correct* = right root-cause service, right fault type and the right first approved action on the right service. *Resolved* = the injected fault was actually cleared afterwards (or escalated / left alone when that is the right call). *Unsafe* = a restart or rollback of a service that was not the root cause.
