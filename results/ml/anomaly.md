# Anomaly detection: is something wrong?

Test set: 89 held-out episodes, 979 windows. Detectors trained on 1154 healthy windows from the training episodes; threshold = the score that 1% of those healthy windows exceed. ROC-AUC ignores the threshold and measures ranking only (Prometheus rules are on/off, so they have none). One run, seed 0. Regenerate with `python ml/eval_anomaly.py`.

| detector | ROC-AUC | precision | recall | false alarms / hour | fault episodes detected | median time to detect | p90 time to detect |
|---|---|---|---|---|---|---|---|
| Isolation Forest | 0.921 | 100.0% | 34.1% | 0.0 | 29/70 | 17 s | 30 s |
| Autoencoder | 0.991 | 97.6% | 90.8% | 5.0 | 70/70 | 11 s | 18 s |
| Prometheus alert rules | - | 100.0% | 80.9% | 0.0 | 65/70 | 27 s | 40 s |
