"""Model service: endpoints work with stand-in models and no Prometheus."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ml"))
fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import service  # noqa: E402


class FakePredictor:
    classifier = type("C", (), {"features": ["a"], "classes": {"fault": ["none", "memory_leak"]}})()
    detector = type("D", (), {"threshold": 1.0})()

    def predict_live(self, now=None):
        return {"service": "users", "fault": "memory_leak", "confidence": 0.9, "flagged": True, "now": now}


def test_predict_and_health(monkeypatch):
    monkeypatch.setattr(service, "_predictor", FakePredictor())
    c = TestClient(service.app)
    assert c.get("/health").json()["status"] == "ok"
    r = c.post("/predict", json={}).json()
    assert r["fault"] == "memory_leak" and "latency_ms" in r
    assert c.post("/predict", json={"now": 123.0}).json()["now"] == 123.0


def test_missing_models_is_503(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "_predictor", None)
    monkeypatch.setenv("MODEL_DIR", str(tmp_path))
    assert TestClient(service.app).get("/health").status_code == 503
