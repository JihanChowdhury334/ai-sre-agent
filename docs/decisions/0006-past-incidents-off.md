# 0006: Keep the lookup of similar past incidents off

**Context.** Retrieval over past incidents is a common addition to on-call agents. The question here was whether it
makes this one better.

**Decision.** It is built and tested but off by default. Before the held-out run the rule was: switch it on only if
two runs both beat the earlier mean of 35.3 of 37 without more unsafe actions. The first run scored 35 with one unsafe
action and 27% more tokens, so the rule could no longer be met and the second run was not paid for.

**Why it did not help.** The six fault types are already explained in the prompt, and the past incidents are of the
same six types. A match mostly repeats what the agent knows, and a wrong match can mislead it: a slow database looked
most like an old connection leak.

**Alternatives.** Embeddings would find matches in free text, but these descriptions use a small fixed vocabulary, and
the search was not the weak part: its best match was right in 34 of 37 held-out incidents. Putting the matches in the
first message instead of behind a tool would save a call, but the search needs the agent's readings first.

**Cost.** One run cannot rule out a small effect in either direction. The code stays as an option to retest when there
are faults the prompt does not cover.
