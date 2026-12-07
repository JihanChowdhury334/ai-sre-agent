# One image per Python service: docker build --build-arg SERVICE=users -f services/Dockerfile services
FROM python:3.13-slim
ARG SERVICE
ENV PYTHONUNBUFFERED=1 PYTHONPATH=/app/shopkit:/app/service LOG_DIR=/logs
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY shopkit/ shopkit/
COPY ${SERVICE}/ service/
WORKDIR /app/service
EXPOSE 8000
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000} --log-level warning"]
