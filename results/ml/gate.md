# The evidence gate on faults the classifier never saw

Data: 300 synthetic episodes. Each fault type is left out of training in turn, so every ML answer on it is wrong. The share of incident windows where the router would use that wrong answer (confidence >= 0.8), without and with the evidence gate. One run, seed 0. Regenerate with `python ml/eval_gate.py`.

'Would act' leaves out the answer 'none', which takes no action.

| left-out fault | incident windows | wrong answer used, no gate | with gate | would act on it, no gate | with gate |
|---|---|---|---|---|---|
| bad_deploy | 296 | 71% | 2% | 0% | 0% |
| cpu_saturation | 233 | 86% | 8% | 0% | 0% |
| db_connection_leak | 283 | 91% | 0% | 91% | 0% |
| db_slow | 219 | 68% | 0% | 67% | 0% |
| memory_leak | 254 | 100% | 0% | 0% | 0% |
| service_down | 219 | 75% | 0% | 41% | 0% |
| **all six** | 1504 | **82%** | **2%** | **33%** | **0%** |

## What it costs on faults it has seen

Normal split, 70 test episodes, 446 incident windows:

| | no gate | with gate |
|---|---|---|
| answered by ML, right | 96% | 93% |
| answered by ML, wrong | 1.1% | 0.2% |
| sent to the LLM | 3% | 7% |

Right answers the gate turns away, by fault (windows): cpu_saturation 7, db_slow 5. These go to the LLM agent, so they cost tokens. The gate only knows a slow database from the 'slow query' log line, which a query must take over 250 ms to write, so milder slowdowns are turned away.
