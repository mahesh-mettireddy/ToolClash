FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    DAILY_CALL_CAP=250 \
    RATE_LIMIT_COMPARE=30 \
    RATE_LIMIT_SUITE=10 \
    RATE_LIMIT_AUDIT=10 \
    RATE_LIMIT_GATE=20

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY schemas.py evaluator.py drift_auditor.py gemini_client.py trace_store.py main.py bundle.py ./
COPY data/ ./data/
COPY examples/ ./examples/
COPY web/ ./web/
RUN python bundle.py

RUN addgroup --system --gid 65532 toolclash && \
    adduser --system --uid 65532 --gid 65532 --no-create-home toolclash && \
    chmod -R a+rX /app

USER 65532:65532

EXPOSE 8080

CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-8080}"]
