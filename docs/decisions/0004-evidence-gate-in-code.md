# 0004: Check answers in code, not in the prompt

**Context.** The prompt says 0.2 CPU cores or more is a problem. In 2 of 3 dev runs the model read 0.27 and still
reported a false alarm. The classifier was confidently wrong about faults it had not seen, and log text can
carry instructions from an attacker.

**Decision.** Plain code reads the telemetry again and has to agree before a restart or rollback is proposed to a
person, before "nothing is wrong" is accepted, and before the router uses an ML answer.

**Alternatives.** A stronger prompt had already been tried, and depends on the model following it. A second LLM as
a judge can be fooled by the same text and costs more tokens. Conformal prediction would make the classifier
less sure of itself, but does nothing for the LLM or for planted text.

**Cost.** Another set of limits to maintain, and some right answers are questioned: 0 of 185 in recorded dev runs,
3 of 96 in held-out ones. A refused agent can always escalate, so the worst case is a slower fix.

**Result.** Held-out accuracy did not clearly change: 35.3 of 37 on average over three runs, 35 in the one run before.
The gate stopped a wrong step in 9 of 111 incidents and no right one, and let one wrong restart through.
