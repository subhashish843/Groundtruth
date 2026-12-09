FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PAPER_ONLY=true \
    STRICT_NO_LLM_ENV=true

WORKDIR /app

# Install minimal runtime libs needed by PDF/HTML parsers
RUN apt-get update && apt-get install -y --no-install-recommends \
    libxml2 \
    libxslt1.1 \
    && rm -rf /var/lib/apt/lists/*

COPY ingestor/requirements.txt /app/ingestor/requirements.txt
RUN pip install --no-cache-dir -r /app/ingestor/requirements.txt

COPY migrations /app/migrations
COPY ingestor /app/ingestor

RUN useradd --create-home --shell /usr/sbin/nologin ingestor_user \
    && chown -R ingestor_user:ingestor_user /app

USER ingestor_user

EXPOSE 8001

ENTRYPOINT ["/bin/sh", "/app/ingestor/entrypoint.sh"]
