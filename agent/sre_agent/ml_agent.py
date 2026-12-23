"""ML-only and hybrid agents.

    ML only:  ask the model service for its answer and act on it, whatever its confidence.
    Hybrid:   ask the model service; if decide() says 'ml' (confident and consistent with the anomaly
              detector) and the evidence gate finds the same fault in the telemetry, act on the ML answer; otherwise run the LLM agent, which investigates with the
              normal tools and proposes fixes that a human approves.

The model answer comes from a callable `predict() -> dict` (see ml/predict.py for its fields): in the eval
it is the FastAPI model service (POST /predict) or the same code in-process. This package does not import
the ML code, so the agent keeps its small set of dependencies.

Remediation goes through the same Toolbox as every other agent: the same approval step, the same trace and
the same grading of unsafe actions.
"""
from __future__ import annotations

import time
from typing import Callable

from . import evidence
from .config import AgentConfig
from .tools import ACTION_FOR_FAULT, Approver, Incident, Toolbox, Trace, auto_approve

Predict = Callable[[], dict]


def decide(answer: dict, threshold: float) -> str:
    """Same rule as ml/predict.py: trust the ML answer only when confident and consistent with the detector."""
    if answer["confidence"] < threshold:
        return "llm"
    if answer["fault"] == "none" and answer.get("flagged"):
        return "llm"
    return "ml"


def _ask_model(trace: Trace, predict: Predict) -> dict:
    t0 = time.time()
    try:
        answer = predict()
    except Exception as exc:  # noqa: BLE001 - a dead model service must not crash the incident
        answer = {"error": f"{type(exc).__name__}: {exc}"}
    trace.steps.append({"n": len(trace.steps) + 1, "t": round(t0 - trace.started, 2), "tool": "ml_predict",
                        "args": {}, "ms": round((time.time() - t0) * 1000), "result": answer})
    return answer


def _act(trace: Trace, tools: Toolbox, answer: dict) -> None:
    fault, service = answer["fault"], answer["service"]
    why = (f"ML model: {fault} in {service} (confidence {answer['confidence']:.2f}, "
           f"anomaly score {answer.get('anomaly_score')})")
    action = ACTION_FOR_FAULT[fault]
    if action != "none":
        tools.call("propose_remediation", {"service": service, "action": action, "reason": why})
    tools.require_remediation = False
    tools.call("submit_diagnosis", {"root_cause_service": service, "fault_type": fault, "summary": why,
                                    "confidence": round(answer["confidence"], 3)})


def run_ml_agent(incident: Incident, predict: Predict, cfg: AgentConfig | None = None,
                 approver: Approver = auto_approve, metrics=None) -> Trace:
    cfg = cfg or AgentConfig()
    trace = Trace(incident, agent="ml")
    tools = Toolbox(cfg, incident, trace, approver, metrics)
    answer = _ask_model(trace, predict)
    if "error" in answer:
        trace.error = f"model service: {answer['error']}"
    else:
        trace.notes.append("route=ml")
        _act(trace, tools, answer)
    trace.finished = time.time()
    return trace


def run_hybrid_agent(incident: Incident, predict: Predict, run_llm: Callable[[Incident], Trace],
                     threshold: float, cfg: AgentConfig | None = None, approver: Approver = auto_approve,
                     metrics=None) -> Trace:
    """run_llm(incident) runs the LLM agent (with its own approver); used only when the router says so."""
    cfg = cfg or AgentConfig()
    started = time.time()
    trace = Trace(incident, agent=f"hybrid@{threshold}")
    answer = _ask_model(trace, predict)
    route = "llm" if "error" in answer else decide(answer, threshold)
    tools = Toolbox(cfg, incident, trace, approver, metrics)
    if route == "ml" and cfg.evidence_gate:
        # Confidence says little about a fault the model never saw, so the telemetry must show the same fault.
        service, fault = answer["service"], answer["fault"]
        ok, _ = tools.check(f"{service}/{fault}", lambda f: evidence.supports_diagnosis(f, service, fault))
        route = "ml" if ok else "llm"
    if route == "ml":
        trace.notes.append("route=ml")
        _act(trace, tools, answer)
        trace.finished = time.time()
        return trace

    llm_trace = run_llm(incident)
    # One trace for the whole incident: the model call first, then the LLM investigation.
    ml_step = trace.steps[0]
    shift = round(llm_trace.started - started, 2)
    for s in llm_trace.steps:
        s["t"] = round(s["t"] + shift, 2)
        s["n"] += 1
    for r in llm_trace.remediations:
        r["t"] = round(r["t"] + shift, 2)
    if llm_trace.diagnosis and "t" in llm_trace.diagnosis:
        llm_trace.diagnosis["t"] = round(llm_trace.diagnosis["t"] + shift, 2)
    llm_trace.steps.insert(0, ml_step)
    for c in llm_trace.evidence_checks:
        c["t"] = round(c["t"] + shift, 2)
    llm_trace.evidence_checks[:0] = trace.evidence_checks
    llm_trace.started = started
    llm_trace.agent = f"hybrid@{threshold}->{llm_trace.agent}"
    llm_trace.notes.insert(0, "route=llm")
    return llm_trace
