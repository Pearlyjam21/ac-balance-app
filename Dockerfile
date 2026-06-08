FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    AC_ROOM_ID=B108 \
    AC_SEX=0 \
    AC_POLL_SECONDS=60 \
    AC_HOST=0.0.0.0 \
    AC_PORT=8765 \
    AC_DB_PATH=/app/data/balance_history.sqlite3

WORKDIR /app
COPY app.py /app/app.py
RUN mkdir -p /app/data

EXPOSE 8765
HEALTHCHECK --interval=60s --timeout=10s --start-period=20s --retries=3 \
  CMD python -c "import json, urllib.request; data=json.load(urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=5)); raise SystemExit(0 if data.get('ok') else 1)"

CMD ["python", "app.py"]
