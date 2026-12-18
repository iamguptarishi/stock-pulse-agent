FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

WORKDIR /app

COPY pyproject.toml README.md ./
COPY config ./config
COPY stock_pulse ./stock_pulse

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir ".[gcp]"

EXPOSE 8080

CMD ["uvicorn", "stock_pulse.server:app", "--host", "0.0.0.0", "--port", "8080"]
