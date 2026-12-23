# 0002: Tune on dev scenarios, report on frozen held-out ones

**Context.** Changing the prompt until all 75 scenarios pass proves only that the prompt fits those scenarios.

**Decision.** Two fixed lists, 38 dev and 37 held-out. Changes are chosen by looking at dev. Held-out is only
scored: once per version, or a fixed number of repeats that are all reported.

**Alternatives.** Scoring on everything gives more data and a number nobody should believe. New random scenarios
for every run avoid overfitting, but two versions can then not be compared.

**Cost.** Known held-out failures stay unfixed until dev shows the same problem. The evidence gate can refuse the
right rollback in `burn-baddeploy-payments`, and that is documented instead of tuned away. With 37 scenarios, one
result moves the score by 2.7 points.
