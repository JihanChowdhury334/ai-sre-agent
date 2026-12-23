"""The recorded-window adapter for the evidence gate reads the same signals the live gate does."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "ml"), str(ROOT / "agent")]
from dataset import load_windows  # noqa: E402
from eval_gate import supported  # noqa: E402


def test_true_answers_are_mostly_supported_and_wrong_ones_are_not():
    w = load_windows(ROOT / "tests" / "fixtures" / "ml_small")
    inc = w["label_is_incident"].to_numpy()
    truth = [{"service": s, "fault": f} for s, f in zip(w["label_faulty_service"], w["label_fault_type"])]
    assert supported(w, truth)[inc].mean() > 0.8
    wrong = {"db_connection_leak": "cpu_saturation", "service_down": "bad_deploy", "memory_leak": "none"}
    rows = inc & w["label_fault_type"].isin(wrong).to_numpy()
    lies = [{"service": a["service"] if wrong.get(a["fault"]) != "none" else "none", "fault": wrong.get(a["fault"], "none")} for a in truth]
    assert rows.any() and supported(w, lies)[rows].mean() < 0.05
