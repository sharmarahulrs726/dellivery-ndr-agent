FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=8000 \
    EVAL_ENABLED=1 \
    STORE_PATH=/app/data/store.json

WORKDIR /app
COPY . /app

# Runtime uses only the Python standard library; no pip install needed.
RUN useradd --create-home appuser && mkdir -p /app/data && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000
CMD ["python", "-m", "app.server"]
