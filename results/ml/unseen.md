# Unseen fault types: unsure, or confidently wrong?

Data: 31 episodes. For each fault type, the classifier is trained on all episodes without it and tested on the incident windows of the episodes with it. The fault model has no class for the left-out fault, so every fault answer is wrong; what matters is how confident it is. One run, seed 0. Regenerate with `python ml/eval_unseen.py`.

'Confidently wrong at t' = wrong fault with probability >= t: the share that would get past a router that trusts the ML answer at threshold t. 'Said none' = the model claimed nothing was wrong.

| left-out fault (chaos name) | episodes | incident windows | mean confidence | confidently wrong at 0.5 | at 0.8 | at 0.9 | said none | right service | most common answer |
|---|---|---|---|---|---|---|---|---|---|
| **seen faults (normal split)** | 8 | 52 | 0.84 | 37% | 23% | 17% | 15% | 54% | cpu_saturation |
| bad_deploy | 8 | 53 | 0.89 | 94% | 79% | 74% | 89% | 13% | none |
| cpu_saturation | 6 | 40 | 0.91 | 98% | 78% | 75% | 100% | 2% | none |
| db_connection_leak | 4 | 28 | 0.69 | 93% | 32% | 7% | 4% | 89% | bad_deploy |
| db_slow | 3 | 22 | 0.74 | 86% | 50% | 41% | 0% | 0% | cpu_saturation |
| memory_leak | 4 | 22 | 1.00 | 100% | 100% | 100% | 100% | 0% | none |
| service_down | 1 | 5 | 0.96 | 100% | 100% | 100% | 0% | 0% | bad_deploy |

For the seen-fault row, 'confidently wrong' counts only real mistakes; its fault accuracy is 62%, mean confidence 0.84 when right and 0.83 when wrong.

## With the routing rule

The Step 6 router only acts on windows the autoencoder flags, and it sends a window to the LLM agent (with human approval) when the classifier is below 0.8 OR says 'none' while the detector says something is wrong. Share of incident windows that end up in each place:

| left-out fault | not flagged (missed) | ML answer, wrong | ML answer, right | sent to LLM + human |
|---|---|---|---|---|
| **seen faults (normal split)** | 0% | 10% | 38% | 52% |
| bad_deploy | 0% | 0% | 0% | 100% |
| cpu_saturation | 0% | 0% | 0% | 100% |
| db_connection_leak | 0% | 32% | 0% | 68% |
| db_slow | 0% | 50% | 0% | 50% |
| memory_leak | 0% | 0% | 0% | 100% |
| service_down | 0% | 100% | 0% | 0% |
