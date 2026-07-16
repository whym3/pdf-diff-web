FROM python:3.12-slim

# Git remains available only for the explicit DIFF_ENGINE=legacy rollback.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git curl \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ app/
COPY static/ static/

RUN useradd -r appuser && mkdir -p /data && chown appuser /data
USER appuser

ENV DATA_DIR=/data \
    JOB_TTL_S=7200 \
    MAX_UPLOAD_MB=200 \
    MAX_WORKERS=2 \
    DIFF_ENGINE=structured

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
