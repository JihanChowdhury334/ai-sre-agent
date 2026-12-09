# Rule baseline vs ML vs LLM vs hybrid

37 held-out scenarios, the same for every agent. One run per agent. Run settings (settle s, develop s): {'baseline': (60.0, 30.0), 'ml': (60.0, 30.0), 'llm': (60.0, 30.0), 'hybrid': (60.0, 30.0)}. Regenerate with `python eval/hybrid_report.py`.

| agent | root cause right | fully correct (incl. right fix) | unsafe actions | mean latency | incidents sent to an LLM / 100 | LLM calls / 100 incidents | tokens / 100 incidents |
|---|---|---|---|---|---|---|---|
| Rule baseline | 33/37 (89.2%) | 33/37 (89.2%) | 1 | 6.2 s | 0.0 | 0.0 | 0 |
| ML only | 26/37 (70.3%) | 26/37 (70.3%) | 2 | 5.4 s | 0.0 | 0.0 | 0 |
| LLM only (nemotron-3-ultra-550b-a55b) | 29/37 (78.4%) | 28/37 (75.7%) | 1 | 45.6 s | 100.0 | 673.0 | 1,748,203 |
| Hybrid (threshold 0.8) | 37/37 (100.0%) | 37/37 (100.0%) | 0 | 17.2 s | 35.1 | 224.3 | 574,381 |

Latency = time from paging the agent to its diagnosis (fixes included). The ML and baseline paths make no LLM calls.

## Accuracy vs threshold

![accuracy vs threshold](accuracy_vs_threshold.png)

Computed from the ML-only and LLM-only runs (see the top of `eval/hybrid_report.py`).

| threshold | root cause right | fully correct | unsafe actions | sent to LLM |
|---|---|---|---|---|
| 0.0 | 73.0% | 73.0% | 2 | 5.4% |
| 0.1 | 78.4% | 78.4% | 0 | 10.8% |
| 0.2 | 78.4% | 78.4% | 0 | 10.8% |
| 0.3 | 78.4% | 78.4% | 0 | 10.8% |
| 0.4 | 78.4% | 78.4% | 0 | 10.8% |
| 0.5 | 78.4% | 78.4% | 0 | 10.8% |
| 0.6 | 86.5% | 86.5% | 0 | 24.3% |
| 0.7 | 91.9% | 91.9% | 0 | 35.1% |
| 0.8 | 94.6% | 94.6% | 0 | 37.8% |
| 0.9 | 94.6% | 94.6% | 0 | 45.9% |
| 1.0 | 78.4% | 75.7% | 1 | 100.0% |

Check against the real hybrid run: same route in 32/37 scenarios, same pass/fail in 35/37. (LLM runs are not deterministic, so some difference is expected.)

Run-to-run variation of the live model: it gave the same answer (service and fault) in the ML-only and the hybrid run in 28/37 scenarios. The telemetry differs a little on every run, so one run is a sample, not a fixed score.
