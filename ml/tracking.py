"""Experiment tracking with MLflow, stored locally in ./mlruns/mlflow.db (SQLite, gitignored).

    from tracking import log_run
    log_run("classifier", params={...}, metrics={...}, artifacts=[path, ...])

Browse past runs with:  mlflow ui --backend-store-uri sqlite:///mlruns/mlflow.db   (then open http://localhost:5000)

Every training or evaluation script logs one run: its settings, its numbers and its report files, so two
runs can be compared side by side. If MLflow is not installed the scripts still work; they just skip this.
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXPERIMENT = "ai-sre-agent"


def _flat(d: dict, prefix: str = "") -> dict:
    out = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flat(v, f"{key}."))
        elif isinstance(v, bool) or v is None or isinstance(v, (int, float)):
            if v is not None:
                out[key] = float(v)
    return out


def log_run(name: str, params: dict, metrics: dict, artifacts: list[Path] = ()) -> str | None:
    """Log one run; returns its id, or None if MLflow is missing or disabled (MLFLOW_DISABLE=1)."""
    if os.getenv("MLFLOW_DISABLE"):
        return None
    try:
        import mlflow
    except ImportError:
        print("(mlflow not installed: run not tracked)")
        return None
    (ROOT / "mlruns").mkdir(exist_ok=True)
    mlflow.set_tracking_uri(os.getenv("MLFLOW_TRACKING_URI", f"sqlite:///{ROOT / 'mlruns' / 'mlflow.db'}"))
    mlflow.set_experiment(EXPERIMENT)
    with mlflow.start_run(run_name=name) as run:
        mlflow.log_params({k: str(v) for k, v in params.items()})
        mlflow.log_metrics(_flat(metrics))
        for a in artifacts:
            if Path(a).exists():
                mlflow.log_artifact(str(a))
        return run.info.run_id
