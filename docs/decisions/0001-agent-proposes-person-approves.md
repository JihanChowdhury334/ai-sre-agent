# 0001: The agent proposes, a person approves

**Context.** A wrong restart or rollback makes an incident worse, and LLM answers vary between runs.

**Decision.** The agent can only propose. A person approves on the command line, on a GitHub issue or through the
API. The agent holds an ops token (restart and rollback); fault injection needs a different token it never gets.

**Alternatives.** Running safe-looking fixes automatically is faster, but "safe-looking" would be judged by the
same model that made the proposal. A read-only agent is safest, but leaves the slowest step to the person.

**Cost.** Every fix waits for someone. In the one live test on a GitHub issue that took 41 seconds. Evals
auto-approve, so they measure the agent and not the person.
