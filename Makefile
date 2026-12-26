# ML layer shortcuts. Run from the repo root with the virtualenv active (see ml/requirements.txt).
#   make train     train + evaluate the classifier and the anomaly detector, save models/ for the model service
#   make eval      the offline evaluations (anomaly vs Prometheus rules, unseen fault types)
#   make compare   Step 6: rule baseline, ML, LLM and hybrid on the 37 held-out scenarios (~5 h, needs the stack + LLM key)
#   make gate      the CI accuracy gate on the small fixed dataset in tests/fixtures/ml_small
#   make serve     build and start the model service (http://localhost:8100/predict)
#   make mlflow-ui browse tracked runs at http://localhost:5000
#   make demo      one narrated live incident (SCENARIO=..., DEMO_AGENT=baseline|llm|ml|hybrid; needs the stack)

PY ?= python
PROVIDER ?= openai_compatible
LLM_MODEL ?= nvidia/nemotron-3.5-super-vl-120b-a12b
THRESHOLD ?= 0.8
HELD_OUT = --split test --settle 60 --develop 30 --out results/hybrid
export REMEDIATION_BACKEND ?= docker

.PHONY: data alerts train eval compare gate serve mlflow-ui test-ml demo

data:
	$(PY) ml/generate.py --episodes 300

alerts:
	$(PY) ml/fetch_alerts.py

train:
	$(PY) ml/train_classifier.py
	$(PY) ml/eval_anomaly.py

eval: alerts
	$(PY) ml/eval_anomaly.py
	$(PY) ml/eval_unseen.py
	$(PY) ml/eval_gate.py
	$(PY) ml/dataset.py

compare:
	$(PY) eval/run_eval.py --agent baseline $(HELD_OUT)
	$(PY) eval/run_eval.py --agent ml $(HELD_OUT)
	$(PY) eval/run_eval.py --agent llm --provider $(PROVIDER) --model $(LLM_MODEL) $(HELD_OUT)
	$(PY) eval/run_eval.py --agent hybrid --provider $(PROVIDER) --model $(LLM_MODEL) --threshold $(THRESHOLD) $(HELD_OUT)
	$(PY) eval/hybrid_report.py

gate:
	MLFLOW_DISABLE=1 $(PY) ml/train_classifier.py --data tests/fixtures/ml_small --out /tmp/ml-gate \
		--model /tmp/ml-gate/classifier.joblib --min-fault-acc 0.70 --min-service-acc 0.65

SCENARIO ?= db_conn_leak-orders-a
DEMO_AGENT ?= baseline
demo:
	$(PY) eval/demo.py --scenario $(SCENARIO) --agent $(DEMO_AGENT) $(if $(filter llm hybrid,$(DEMO_AGENT)),--provider $(PROVIDER) --model $(LLM_MODEL))

serve:
	docker compose up -d --build model

mlflow-ui:
	mlflow ui --backend-store-uri sqlite:///mlruns/mlflow.db

test-ml:
	$(PY) -m pytest tests/test_ml_*.py -q
