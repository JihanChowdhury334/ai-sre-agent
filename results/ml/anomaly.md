# Anomaly detection: is something wrong?

Test set: 10 held-out episodes, 110 windows. Detectors trained on 95 healthy windows from the training episodes; threshold = the score that 1% of those healthy windows exceed. ROC-AUC ignores the threshold and measures ranking only (Prometheus rules are on/off, so they have none). One run, seed 0. Regenerate with `python ml/eval_anomaly.py`.

| detector | ROC-AUC | precision | recall | false alarms / hour | fault episodes detected | median time to detect | p90 time to detect |
|---|---|---|---|---|---|---|---|
| Isolation Forest | 0.979 | - | 0.0% | 0.0 | 0/8 | - | - |
| Autoencoder | 0.997 | 88.1% | 100.0% | 31.7 | 8/8 | 6 s | 12 s |
| Prometheus alert rules | - | 100.0% | 63.5% | 0.0 | 7/8 | 28 s | 65 s |
