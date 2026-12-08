"""The ML path of the hybrid router: detector -> classifier -> one answer with a confidence.

    from predict import Predictor
    p = Predictor.load()                   # models/detector.joblib + models/classifier.joblib
    p.predict(windows)                     # windows: raw telemetry windows of one stream, oldest first
    p.predict_live()                       # same, from Prometheus and the logs right now

The answer is for the LAST window:
    flagged         the anomaly detector thinks something is wrong
    anomaly_score   its score (higher = less like the healthy training windows)
    service, fault  the classifier's combined answer (see combine)
    confidence      min(P(fault), P(service)) for that answer
    probabilities   both full probability tables, for the trace

decide(answer, threshold) is the routing rule the hybrid agent uses.
"""
import sys
from pathlib import Path

import joblib
import pandas as pd

ML = Path(__file__).resolve().parent
sys.path.insert(0, str(ML))
from features import build_features  # noqa: E402

ROOT = ML.parent
MODELS = ROOT / "models"
FAULT_SERVICE = {"db_slow": "postgres", "none": "none"}  # faults whose root cause is fixed by definition


def combine(p_service: dict[str, float], p_fault: dict[str, float]) -> dict:
    """One consistent answer from the two separate models.

    The service and fault models are trained separately, so their top answers can disagree (e.g. fault
    db_slow with service users). The fault decides: db_slow is always postgres, none is always none, and any
    other fault goes to the most likely real service (users, orders or payments).
    """
    fault = max(p_fault, key=p_fault.get)
    if fault in FAULT_SERVICE:
        service = FAULT_SERVICE[fault]
    else:
        apps = {s: v for s, v in p_service.items() if s not in ("none", "postgres")}
        service = max(apps, key=apps.get)
    conf = min(p_fault[fault], p_service.get(service, 0.0))
    return {"service": service, "fault": fault, "confidence": float(conf)}


def decide(answer: dict, threshold: float) -> str:
    """'ml' = trust the ML answer; 'llm' = hand the incident to the LLM agent (with human approval).

    Trust it only if it is confident AND consistent with the detector: a confident 'none' while the
    detector says something is wrong is a disagreement (Step 5 showed unseen faults often look like
    'none' to the classifier), so that goes to the LLM too.
    """
    if answer["confidence"] < threshold:
        return "llm"
    if answer["fault"] == "none" and answer["flagged"]:
        return "llm"
    return "ml"


class Predictor:
    def __init__(self, detector, classifier):
        self.detector, self.classifier = detector, classifier

    @classmethod
    def load(cls, models: Path = MODELS) -> "Predictor":
        return cls(joblib.load(models / "detector.joblib"), joblib.load(models / "classifier.joblib"))

    def predict(self, windows: pd.DataFrame) -> dict:
        X = build_features(windows).iloc[[-1]]
        proba = self.classifier.predict_proba(X)
        p_service = {k: float(v) for k, v in proba["service"].iloc[0].items()}
        p_fault = {k: float(v) for k, v in proba["fault"].iloc[0].items()}
        score = float(self.detector.score(X)[0])
        return {**combine(p_service, p_fault), "flagged": bool(score > self.detector.threshold),
                "anomaly_score": round(score, 4), "anomaly_threshold": round(float(self.detector.threshold), 4),
                "window_end": float(windows["meta_window_end"].iloc[-1]) if "meta_window_end" in windows else None,
                "probabilities": {"service": _top(p_service), "fault": _top(p_fault)}}

    def predict_live(self, now: float | None = None) -> dict:
        from live import recent_windows
        return self.predict(recent_windows(now))


def _top(p: dict[str, float], k: int = 3) -> dict[str, float]:
    return {c: round(v, 3) for c, v in sorted(p.items(), key=lambda kv: -kv[1])[:k]}


if __name__ == "__main__":
    import json
    print(json.dumps(Predictor.load().predict_live(), indent=1))
    sys.exit(0)
