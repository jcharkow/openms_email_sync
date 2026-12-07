# Small, dependency-free image: Python standard library only.
FROM python:3.12-alpine

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    STATE_PATH=/data/last_run.json

RUN adduser -D -H -u 10001 signup && mkdir -p /data && chown signup /data
WORKDIR /app
COPY src/ /app/src/

USER signup
VOLUME ["/data"]
ENTRYPOINT ["python", "-m", "signup"]
