# syntax=docker/dockerfile:1
# The model service (ml/service.py). Models are mounted at /models, not baked in, so retraining needs no rebuild.
FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 MODEL_DIR=/models LOG_DIR=/logs
WORKDIR /app
COPY requirements-serve.txt .
# Optional: --secret id=ca,src=<ca.pem> when building behind a TLS-intercepting proxy (no-op otherwise)
RUN --mount=type=secret,id=ca,required=false \
    pip install --no-cache-dir $( [ -s /run/secrets/ca ] && echo --cert /run/secrets/ca ) -r requirements-serve.txt
COPY *.py ./
EXPOSE 8100
CMD ["uvicorn", "service:app", "--host", "0.0.0.0", "--port", "8100", "--log-level", "warning"]
