# The incident dataset

Training data for the ML layer comes from `ml/generate.py`. It runs many short chaos *episodes* against the
Docker Compose stack and records what an SRE would see. Nothing here is downloaded or hand-labelled.

```bash
python ml/generate.py --episodes 300      # resumable: rerun the same command to continue
python ml/dataset.py                      # size and class balance of what is on disk
```

## One episode

| phase | length | what happens |
|---|---|---|
| reset | ~7 s | `docker restart` of users, orders and payments (fresh processes), then each is reset to its stable version |
| warm-up | 20 s | k6 traffic starts; nothing is recorded |
| recording | 180 s | telemetry is recorded; at a random moment 45-120 s in, one fault is injected (or nothing) |
| export | ~5 s | the recording is cut into windows and written to Parquet |

So one episode takes about **213 s (3.6 minutes)** of wall-clock time. 300 episodes take about **18 hours**.

**What gets randomized, per episode** (all from a generator seeded with `(seed, episode number)`, so episode
42 is the same plan every time):

- **Fault:** none (about 20% of episodes) or one of `memory_leak`, `cpu_hog`, `db_conn_leak`, `slow_db`,
  `bad_deploy`, `unavailable`, chosen uniformly.
- **Target service:** users, orders or payments. A slow database is injected into all three services at once
  and labelled `postgres`.
- **Intensity:** a number from 0 to 1 that sets the fault's strength:
  - memory leak: 0.2 to 2.5 MB per request
  - CPU hog: 8 to 80 ms of CPU burn per request
  - slow DB: 0.1 to 0.7 s extra per query
  - bad deploy: 8% to 60% of requests fail

  A DB connection leak and an outage have no intensity.
- **Start time:** the fault starts 45 to 120 s into the recording, so every episode has normal windows first.
- **Traffic shape** (`load/k6_shape.js`): base rate 10 to 30 requests/s, a slow sine-wave drift of up to ±25%,
  and ±5-20% random noise every 5 s.
- **Decoys** (in 50% of no-fault episodes and 30% of fault episodes): either a harmless deploy on a random
  service, or a traffic spike of 1.8 to 3 times the base rate for 20-30 s. These are the false-alarm cases: they
  look like something changed, but nothing is broken.

## One row = one window

Each episode is cut into **11 windows**. A window is 30 s long and a new one starts every 15 s, so neighboring
windows overlap by half. That is why the data must be split by episode, never by row (see
[LEARN_ML.md](LEARN_ML.md)).

Columns come in three groups. Only the first group may be used as model input.

### 1. Telemetry: `<service>__<name>` (66 columns)

The same 20 columns exist for each of `users`, `orders` and `payments`. All of them are read from
Prometheus (scraped every 5 s) or from the service's JSON log, over the 30 s window that ends at
`meta_window_end`.

| name | source | meaning |
|---|---|---|
| `up` | Prometheus `min_over_time(up[30s])` | 1 if every scrape in the window worked, 0 if any failed (service down) |
| `rps` | `rate(http_requests_total[30s])` | requests per second, excluding /health and /metrics |
| `err_rps` | same, `status=~"5.."` | 5xx responses per second |
| `p50_ms`, `p95_ms` | `histogram_quantile` over `http_request_duration_seconds` | median and 95th percentile latency |
| `cpu` | `rate(process_cpu_seconds_total[30s])` | CPU cores in use |
| `rss_mb` | `avg_over_time(process_resident_memory_bytes[30s])` | average memory (RSS) in MB |
| `rss_slope_mb_min` | `deriv(process_resident_memory_bytes[30s])` | memory growth in MB per minute (linear fit over the 6 samples) |
| `pool_in_use` | `avg_over_time(db_pool_in_use[30s])` | DB connections checked out, on average |
| `pool_waiting` | `max_over_time(db_pool_waiting[30s])` | most requests queued for a DB connection at any one time |
| `pool_max` | `db_pool_max` | pool size (constant, 5) |
| `db_p95_ms` | `histogram_quantile` over `db_query_duration_seconds` | 95th percentile DB query time |
| `log_warning`, `log_error`, `log_critical` | service log | number of log lines at that level |
| `log_slow_query` | service log | "slow query" lines (a query took more than 250 ms) |
| `log_pool_timeout` | service log | errors mentioning `PoolTimeout` (no DB connection free within 2 s) |
| `log_unhandled` | service log | "unhandled exception in request handler" lines |
| `log_crash` | service log | "worker process exited unexpectedly" lines |
| `deploys` | service log | "deployed new version" lines: a deploy event, good or bad (the version string is not used) |

Orders also has six dependency columns, because it calls users and payments:

| name | meaning |
|---|---|
| `call_users_ok_rps`, `call_users_error_rps` | calls from orders to users per second, by outcome |
| `call_payments_ok_rps`, `call_payments_error_rps` | the same for payments |
| `log_dep_users_fail`, `log_dep_payments_fail` | orders log lines like "call to users failed" or "users returned 503" |

A value can be missing (NaN) when the service was down and Prometheus had no sample. Features handle that.

### 2. Labels: `label_*` (targets only)

| column | meaning |
|---|---|
| `label_is_incident` | True once the fault has been active for at least 10 s inside this window |
| `label_faulty_service` | the broken service (`users`, `orders`, `payments`, `postgres`), or `none` |
| `label_fault_type` | `memory_leak`, `cpu_saturation`, `db_connection_leak`, `db_slow`, `bad_deploy`, `service_down`, or `none` |
| `label_fault_age_s` | seconds since the fault started (negative before it starts, NaN with no fault). Used only to measure time-to-detect. |

### 3. Bookkeeping: `meta_*` (never model input)

| column | meaning |
|---|---|
| `meta_episode` | episode number: the unit for train/test splits |
| `meta_window` | window number in the episode (0-10) |
| `meta_window_end` | Unix time the window ends |
| `meta_t_s` | seconds from the start of recording to the window end |
| `meta_episode_fault`, `meta_episode_target` | what was injected in this episode (even in windows before it started) |
| `meta_intensity` | fault strength from 0 to 1 |
| `meta_decoy` | `deploy`, `spike` or `none` |
| `meta_base_rps` | the episode's base traffic rate |

The `meta_episode_*` columns would give the answer away, so features never read them. They exist to analyze
results, for example accuracy by intensity.

## How labels are made, and why they can't leak

1. The generator decides the plan (fault, target, time, intensity) and injects it through `/admin/chaos`
   using the admin token. It writes what it did, with exact timestamps, to `data/episodes/ep_NNNNN.json`.
   That file is the **chaos log**.
2. Labels for each window are computed from the chaos log alone (`window_labels` in `ml/generate.py`).
3. Telemetry is read from Prometheus and the log files. The export code never calls an admin endpoint, and a
   unit test (`tests/test_ml_generate.py`) fails if it ever does.
4. Telemetry carries no fault names. Deploys count as events, and the version string is never used, so a bad
   deploy and a harmless one look identical until errors appear.

One subtle point: the first window after a fault starts can show a few errors and still be labelled normal,
because the fault was active for less than 10 s of it. That is deliberate. It marks the point where there is
almost nothing to see yet.

## Class balance

Generated on one Windows PC (Docker Desktop with WSL 2), 300 episodes, seed 7. The data is on the `ml-data` branch: `git archive origin/ml-data data | tar -x` puts it in `data/`. Regenerate this section with `python ml/dataset.py --md`.

episodes: 300, windows: 3300, telemetry columns: 66
incident windows: 1504 (45.6%), normal windows: 1796

**episodes by injected fault**

| value | count | share |
|---|---|---|
| none | 63 | 21.0% |
| bad_deploy | 47 | 15.7% |
| db_connection_leak | 44 | 14.7% |
| memory_leak | 41 | 13.7% |
| cpu_saturation | 37 | 12.3% |
| db_slow | 34 | 11.3% |
| service_down | 34 | 11.3% |

**episodes by target**

| value | count | share |
|---|---|---|
| payments | 74 | 24.7% |
| orders | 69 | 23.0% |
| none | 63 | 21.0% |
| users | 60 | 20.0% |
| postgres | 34 | 11.3% |

**episodes by decoy**

| value | count | share |
|---|---|---|
| none | 201 | 67.0% |
| deploy | 55 | 18.3% |
| spike | 44 | 14.7% |

**windows by label_fault_type**

| value | count | share |
|---|---|---|
| none | 1796 | 54.4% |
| bad_deploy | 296 | 9.0% |
| db_connection_leak | 283 | 8.6% |
| memory_leak | 254 | 7.7% |
| cpu_saturation | 233 | 7.1% |
| db_slow | 219 | 6.6% |
| service_down | 219 | 6.6% |

**windows by label_faulty_service**

| value | count | share |
|---|---|---|
| none | 1796 | 54.4% |
| payments | 478 | 14.5% |
| orders | 427 | 12.9% |
| users | 380 | 11.5% |
| postgres | 219 | 6.6% |
