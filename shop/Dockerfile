FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    DAILY_CALL_CAP=200 \
    TRACE_STORE_BACKEND=firestore

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY schemas.py gemini_client.py trace_store.py ./
COPY shop/ ./shop/

RUN addgroup --system --gid 65532 shopuser && \
    adduser --system --uid 65532 --gid 65532 --no-create-home shopuser && \
    chmod -R a+rX /app

USER 65532:65532

EXPOSE 8080

CMD ["sh", "-c", "exec uvicorn shop.app:app --host 0.0.0.0 --port ${PORT:-8080}"]
