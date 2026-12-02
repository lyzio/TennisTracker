FROM docker.io/library/python:3.13-slim-trixie
LABEL org.opencontainers.image.source="https://github.com/lyzio/TennisTracker" org.opencontainers.image.licenses="AGPL-3.0-only"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app/ .
USER 1000:1000
EXPOSE 8000
# One worker on purpose: the wrong-PIN counter lives in memory.
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "1", "--threads", "4", "app:app"]
