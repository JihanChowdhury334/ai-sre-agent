# Root-cause classifier (XGBoost)

Data: 30 episodes, 330 windows, 130 features. Split by episode: 20 train / 10 test episodes (220 / 110 windows). One training run, seed 0.

Regenerate with `python ml/train_classifier.py`.

| target | accuracy (all test windows) | macro-F1 (all test windows) | accuracy (incident windows only) |
|---|---|---|---|
| service | 70.9% | 0.565 | 38.5% |
| fault | 76.4% | 0.442 | 50.0% |

Both service and fault type right: 26.9% of incident windows, 65.5% of all test windows.

## Confusion matrix: service

Rows are the truth, columns what the model said. Counts are test windows.

| true \ predicted | none | orders | payments | postgres | users |
|---|---|---|---|---|---|
| **none** | 58 | 0 | 0 | 0 | 0 |
| **orders** | 3 | 10 | 0 | 0 | 0 |
| **payments** | 18 | 0 | 4 | 0 | 0 |
| **postgres** | 1 | 0 | 0 | 6 | 0 |
| **users** | 8 | 2 | 0 | 0 | 0 |

## Top features: service

| feature | share of total gain |
|---|---|
| `orders:pool_waiting` | 13.4% |
| `payments:err_ratio_z` | 10.3% |
| `users:error_logs_per_req` | 5.9% |
| `users:rss_mb_delta` | 5.0% |
| `users:db_p95_ms` | 4.5% |
| `payments:err_ratio` | 3.8% |
| `payments:p50_ms` | 3.3% |
| `orders:p50_ms` | 3.3% |
| `orders:err_ratio` | 3.0% |
| `orders:cpu` | 2.9% |
| `orders:unhandled_per_req` | 2.7% |
| `orders:err_ratio_z` | 2.6% |
| `users:callers_see_errors` | 2.5% |
| `global:max_err_ratio` | 2.1% |
| `orders:cpu_std` | 2.0% |

## Confusion matrix: fault

Rows are the truth, columns what the model said. Counts are test windows.

| true \ predicted | bad_deploy | cpu_saturation | db_connection_leak | db_slow | memory_leak | none | service_down |
|---|---|---|---|---|---|---|---|
| **bad_deploy** | 5 | 0 | 0 | 0 | 0 | 8 | 0 |
| **cpu_saturation** | 0 | 13 | 0 | 0 | 0 | 1 | 0 |
| **db_connection_leak** | 0 | 0 | 8 | 0 | 0 | 0 | 0 |
| **db_slow** | 0 | 7 | 0 | 0 | 0 | 0 | 0 |
| **memory_leak** | 0 | 0 | 0 | 0 | 0 | 5 | 0 |
| **none** | 0 | 0 | 0 | 0 | 0 | 58 | 0 |
| **service_down** | 5 | 0 | 0 | 0 | 0 | 0 | 0 |

## Top features: fault

| feature | share of total gain |
|---|---|
| `global:max_err_ratio` | 10.6% |
| `users:db_p95_ms` | 8.5% |
| `orders:err_ratio` | 6.9% |
| `orders:err_ratio_z` | 6.4% |
| `payments:p50_ms` | 5.7% |
| `orders:cpu` | 5.6% |
| `payments:rss_slope` | 5.4% |
| `orders:p50_ms` | 5.2% |
| `payments:cpu` | 3.9% |
| `orders:rss_mb` | 3.6% |
| `payments:p95_ms` | 3.3% |
| `orders:p95_ms` | 3.2% |
| `payments:p95_ms_std` | 3.0% |
| `orders:rss_mb_delta` | 2.2% |
| `payments:rss_mb` | 1.8% |
