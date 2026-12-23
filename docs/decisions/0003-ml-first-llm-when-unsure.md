# 0003: ML first, LLM when unsure

**Context.** The classifier answers without any LLM call but only knows the faults it was trained on. The LLM
handles unusual incidents, but took about 46 seconds and 17,000 tokens per incident.

**Decision.** Use the classifier's answer when its confidence is at least 0.8 and the anomaly detector agrees.
Otherwise run the LLM agent.

**Alternatives.** LLM only: simpler, scored 28/37 in the same comparison. ML only: cheapest, scored 26/37.

**Cost.** Two systems to maintain, and a threshold to choose. Confidence turned out to be a poor guard against
unknown faults, which led to [0004](0004-evidence-gate-in-code.md).
