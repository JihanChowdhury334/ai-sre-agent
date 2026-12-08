"""Unit tests for the ML data generator: plans are reproducible and labels follow the chaos log only."""
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ml"))

import generate as g  # noqa: E402


def test_plan_is_reproducible_and_seeded():
    assert g.plan_episode(7, 42) == g.plan_episode(7, 42)
    assert g.plan_episode(7, 42) != g.plan_episode(8, 42)


def test_plans_cover_every_fault_and_some_no_fault():
    plans = [g.plan_episode(7, i) for i in range(300)]
    faults = {p["fault"] for p in plans}
    assert faults == set(g.FAULT_LABEL) | {None}
    assert 0.1 < sum(p["fault"] is None for p in plans) / len(plans) < 0.3
    for p in plans:
        if p["fault"] == "slow_db":
            assert p["target"] == "postgres"
        elif p["fault"]:
            assert p["target"] in g.SERVICES and 45 <= p["fault_at_s"] <= 120
        else:
            assert p["target"] is None and p["fault_at_s"] is None


def test_k6_stages_cover_the_episode_and_spikes_raise_the_rate():
    plan = g.plan_episode(7, 0)
    plan["decoys"] = [{"kind": "spike", "at_s": 60, "len_s": 20, "factor": 3.0}]
    stages = g.k6_stages(plan)
    assert sum(int(s["duration"][:-1]) for s in stages) >= g.WARMUP_S + g.RECORD_S
    during = stages[(g.WARMUP_S + 60) // 5]["target"]
    assert during > 1.8 * plan["traffic"]["base_rps"] * (1 - plan["traffic"]["drift"] - plan["traffic"]["noise"])


def test_window_labels_need_ten_seconds_of_fault_inside_the_window():
    ep = {"fault_at": 1000.0, "target": "orders", "fault": "memory_leak"}
    before = g.window_labels(ep, 995.0)
    assert before["label_is_incident"] is False and before["label_fault_type"] == "none"
    assert before["label_fault_age_s"] == -5.0
    assert g.window_labels(ep, 1005.0)["label_is_incident"] is False   # only 5 s of fault so far
    hit = g.window_labels(ep, 1010.0)
    assert hit["label_is_incident"] is True
    assert hit["label_faulty_service"] == "orders" and hit["label_fault_type"] == "memory_leak"


def test_no_fault_episode_is_never_an_incident():
    ep = {"fault_at": None, "target": None, "fault": None}
    lab = g.window_labels(ep, 2000.0)
    assert lab["label_is_incident"] is False and lab["label_faulty_service"] == "none"
    assert math.isnan(lab["label_fault_age_s"])


def test_telemetry_export_never_touches_the_chaos_endpoint():
    """The export code may read Prometheus and logs only. /admin/chaos is for injecting, in run_episode."""
    import inspect
    src = inspect.getsource(g.export_windows)
    assert "/admin" not in src and "admin(" not in src


def test_live_path_reads_only_telemetry():
    """Everything the model service runs: no admin endpoints, no chaos state, no admin token, no labels."""
    import ast
    ml = Path(__file__).resolve().parents[1] / "ml"
    for name in ("telemetry_export.py", "live.py", "predict.py", "service.py", "features.py", "anomaly.py"):
        tree = ast.parse((ml / name).read_text())
        for node in ast.walk(tree):   # drop docstrings; ast.unparse drops comments
            body = getattr(node, "body", None)
            if isinstance(body, list) and body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                node.body = body[1:] or [ast.Pass()]
        src = ast.unparse(tree)
        for bad in ("/admin", "admin(", "ADMIN_TOKEN", "chaos", "label_", "stack import"):
            assert bad not in src, f"{name} contains {bad!r}"
