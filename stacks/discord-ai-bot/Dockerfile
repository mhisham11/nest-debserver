FROM python:3.12-slim AS builder

WORKDIR /build
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

RUN groupadd -r -g 1000 botuser && useradd -r -u 1000 -g botuser -m botuser

COPY --from=builder /install /usr/local
COPY bot/ /app/bot/
COPY data/ /app/default_data/

RUN mkdir -p /app/data && chown -R botuser:botuser /app

USER botuser

CMD ["python", "-m", "bot.main"]
