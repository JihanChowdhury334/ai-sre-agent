"""The model service: the ML path of the hybrid router behind HTTP, for the agent to call as a tool.

    uvicorn service:app --app-dir ml --port 8100         # or: docker compose up model

    GET  /health     {"status": "ok", "models": {...}} once both models are loaded
    POST /predict    body {} -> answer for the last 30 s, read live from Prometheus and the service logs
                     body {"now": <unix time>} -> the answer for an earlier moment (still within retention)

The answer has: flagged, anomaly_score, service, fault, confidence, probabilities (see ml/predict.py).
The service reads only Prometheus (PROMETHEUS_URL) and the log files (LOG_DIR): what an SRE would see.
It never talks to the services' admin endpoints.
"""
import os
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from predict import MODELS, Predictor

app = FastAPI(title="ai-sre-agent model service")
_predictor: Predictor | None = None
_loaded_at: float | None = None


def predictor() -> Predictor:
    global _predictor, _loaded_at
    if _predictor is None:
        models = Path(os.getenv("MODEL_DIR", str(MODELS)))
        try:
            _predictor = Predictor.load(models)
        except FileNotFoundError as exc:
            raise HTTPException(503, f"model files missing in {models}: run `make train` first") from exc
        _loaded_at = time.time()
    return _predictor


class PredictRequest(BaseModel):
    now: float | None = None


@app.get("/health")
def health() -> dict:
    p = predictor()
    return {"status": "ok", "loaded_at": _loaded_at, "features": len(p.classifier.features),
            "fault_classes": p.classifier.classes["fault"], "detector_threshold": p.detector.threshold}


@app.post("/predict")
def predict(req: PredictRequest | None = None) -> dict:
    t0 = time.time()
    answer = predictor().predict_live((req or PredictRequest()).now)
    answer["latency_ms"] = round((time.time() - t0) * 1000)
    return answer
