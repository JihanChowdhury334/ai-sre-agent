# Root-cause classifier (XGBoost)

Data: 300 episodes, 3300 windows, 130 features. Split by episode: 211 train / 89 test episodes (2321 / 979 windows). One training run, seed 0.

Regenerate with `python ml/train_classifier.py`. The numbers below are from the model trained on the train episodes only; the saved model (models/classifier.joblib) is then refit on all episodes.

| target | accuracy (all test windows) | macro-F1 (all test windows) | accuracy (incident windows only) |
|---|---|---|---|
| service | 97.9% | 0.979 | 96.6% |
| fault | 98.2% | 0.981 | 98.0% |

Both service and fault type right: 96.2% of incident windows, 97.3% of all test windows.

## Confusion matrix: service

Rows are the truth, columns what the model said. Counts are test windows.

| true \ predicted | none | orders | payments | postgres | users |
|---|---|---|---|---|---|
| **none** | 527 | 1 | 1 | 1 | 3 |
| **orders** | 13 | 117 | 0 | 0 | 0 |
| **payments** | 1 | 0 | 124 | 0 | 0 |
| **postgres** | 0 | 0 | 0 | 69 | 0 |
| **users** | 1 | 0 | 0 | 0 | 121 |

## Top features: service

| feature | share of total gain |
|---|---|
| `global:services_with_slow_db` | 9.9% |
| `payments:db_p95_ms` | 7.8% |
| `orders:db_p95_ms` | 7.7% |
| `payments:callers_see_errors` | 5.2% |
| `global:max_err_ratio` | 5.0% |
| `users:callers_see_errors` | 5.0% |
| `payments:up` | 4.9% |
| `global:services_with_errors` | 4.4% |
| `users:up` | 4.2% |
| `orders:err_ratio` | 3.2% |
| `orders:unhandled_per_req` | 3.0% |
| `users:unhandled_per_req` | 2.6% |
| `payments:err_ratio` | 2.5% |
| `users:db_p95_ms` | 2.1% |
| `orders:p50_ms` | 2.0% |

## Confusion matrix: fault

Rows are the truth, columns what the model said. Counts are test windows.

| true \ predicted | bad_deploy | cpu_saturation | db_connection_leak | db_slow | memory_leak | none | service_down |
|---|---|---|---|---|---|---|---|
| **bad_deploy** | 88 | 0 | 0 | 0 | 0 | 4 | 0 |
| **cpu_saturation** | 0 | 66 | 0 | 0 | 0 | 0 | 0 |
| **db_connection_leak** | 0 | 0 | 80 | 0 | 0 | 0 | 0 |
| **db_slow** | 0 | 0 | 0 | 69 | 0 | 0 | 0 |
| **memory_leak** | 0 | 0 | 0 | 0 | 68 | 5 | 0 |
| **none** | 2 | 0 | 0 | 2 | 1 | 524 | 4 |
| **service_down** | 0 | 0 | 0 | 0 | 0 | 0 | 66 |

## Top features: fault

| feature | share of total gain |
|---|---|
| `payments:unhandled_per_req` | 11.7% |
| `global:services_with_slow_db` | 10.6% |
| `global:services_with_errors` | 6.5% |
| `global:max_err_ratio` | 6.1% |
| `orders:err_ratio` | 5.2% |
| `global:services_down` | 5.2% |
| `orders:unhandled_per_req` | 4.1% |
| `users:unhandled_per_req` | 3.8% |
| `orders:db_p95_ms` | 3.2% |
| `orders:cpu` | 2.9% |
| `orders:p95_ms` | 2.7% |
| `orders:p50_ms` | 2.6% |
| `users:db_p95_ms` | 2.6% |
| `payments:db_p95_ms` | 2.1% |
| `orders:up` | 1.7% |
