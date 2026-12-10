# Unseen fault types: unsure, or confidently wrong?

Data: 300 episodes. For each fault type, the classifier is trained on all episodes without it and tested on the incident windows of the episodes with it. The fault model has no class for the left-out fault, so every fault answer is wrong; what matters is how confident it is. One run, seed 0. Regenerate with `python ml/eval_unseen.py`.

'Confidently wrong at t' = wrong fault with probability >= t: the share that would get past a router that trusts the ML answer at threshold t. 'Said none' = the model claimed nothing was wrong.

| left-out fault (chaos name) | episodes | incident windows | mean confidence | confidently wrong at 0.5 | at 0.8 | at 0.9 | said none | right service | most common answer |
|---|---|---|---|---|---|---|---|---|---|
| **seen faults (normal split)** | 70 | 446 | 0.99 | 2% | 1% | 1% | 2% | 97% | bad_deploy |
| bad_deploy | 47 | 296 | 0.93 | 98% | 86% | 79% | 99% | 25% | none |
| cpu_saturation | 37 | 233 | 0.93 | 94% | 89% | 82% | 96% | 2% | none |
| db_connection_leak | 44 | 283 | 0.96 | 99% | 96% | 94% | 0% | 99% | cpu_saturation |
| db_slow | 34 | 219 | 0.91 | 94% | 81% | 77% | 4% | 0% | db_connection_leak |
| memory_leak | 41 | 254 | 1.00 | 100% | 100% | 100% | 100% | 0% | none |
| service_down | 34 | 219 | 1.00 | 100% | 100% | 100% | 34% | 61% | bad_deploy |

For the seen-fault row, 'confidently wrong' counts only real mistakes; its fault accuracy is 98%, mean confidence 0.99 when right and 0.85 when wrong.

## With the routing rule

The Step 6 router only acts on windows the autoencoder flags, and it sends a window to the LLM agent (with human approval) when the classifier is below 0.8 OR says 'none' while the detector says something is wrong. Share of incident windows that end up in each place:

| left-out fault | not flagged (missed) | ML answer, wrong | ML answer, right | sent to LLM + human |
|---|---|---|---|---|
| **seen faults (normal split)** | 9% | 0% | 88% | 2% |
| bad_deploy | 31% | 0% | 0% | 69% |
| cpu_saturation | 0% | 0% | 0% | 100% |
| db_connection_leak | 0% | 96% | 0% | 4% |
| db_slow | 0% | 79% | 0% | 21% |
| memory_leak | 0% | 0% | 0% | 100% |
| service_down | 5% | 66% | 0% | 29% |
