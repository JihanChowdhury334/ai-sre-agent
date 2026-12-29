# Saying "I don't know" on unseen faults: confidence vs conformal vs distance

Data: 300 synthetic episodes. Each fault type is left out of training in turn; every answer on it is wrong, so the best a rule can do is abstain. Settings fixed in advance: confidence >= 0.8, conformal alpha 0.1, distance = mean to 5 nearest training incidents, limit at the 95th percentile of calibration incidents. One run. Regenerate with `python ml/eval_novelty.py`.

No evidence gate here: this is the classifier alone. 'Wrong answer used' counts any accepted answer, 'would act' leaves out the answer 'none' (no action).

| left-out fault | windows | wrong answer used: confidence | conformal | distance | would act: confidence | conformal | distance |
|---|---|---|---|---|---|---|---|
| bad_deploy | 296 | 83% | 66% | 69% | 0% | 0% | 0% |
| cpu_saturation | 233 | 81% | 64% | 0% | 0% | 0% | 0% |
| db_connection_leak | 283 | 98% | 60% | 0% | 98% | 60% | 0% |
| db_slow | 219 | 87% | 69% | 0% | 84% | 68% | 0% |
| memory_leak | 254 | 100% | 100% | 0% | 0% | 0% | 0% |
| service_down | 219 | 100% | 99% | 84% | 66% | 65% | 53% |
| **all six** | 1504 | **91%** | **75%** | **26%** | **40%** | **31%** | **8%** |

Over 3 calibration splits, wrong answer used (all six): confidence 91%-91%, conformal 69%-75%, distance 23%-26%; would act: confidence 39%-40%, conformal 23%-31%, distance 8%-8%; seen faults answered right: confidence 96%-97%, conformal 88%-92%, distance 92%-96%.

## What each rule costs on faults it has seen

Normal split, 446 test incident windows:

| | confidence | conformal | distance |
|---|---|---|---|
| answered, right | 97% | 88% | 96% |
| answered, wrong | 1% | 1% | 1% |
| abstained (goes to the LLM) | 2% | 11% | 3% |

Conformal sets on seen faults hold the true fault in 88% of windows (target 90%), mean set size 0.89.

## Together with the evidence gate

The router's real answer is a service and a fault, used at joint confidence >= 0.8; it counts as right only when both are right (as in gate.md). Same models and limits as above.

| | no gate | gate | gate + distance |
|---|---|---|---|
| unseen faults: wrong answer used | 81% | 2% | 0% |
| unseen faults: would act on it | 32% | 0% | 0% |
| seen faults: answered by ML, right | 94% | 92% | 91% |
| seen faults: answered by ML, wrong | 1.1% | 0.2% | 0.2% |
| seen faults: sent to the LLM | 5% | 8% | 9% |

Over 3 calibration splits: unseen wrong answer used no gate 78%-83%, gate 2%-2%, gate + distance 0%-0%; seen faults answered right no gate 94%-95%, gate 91%-93%, gate + distance 87%-91%.
