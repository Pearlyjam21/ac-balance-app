FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    AC_ROOM_ID=B108 \
    AC_SEX=0 \
    AC_POLL_SECONDS=60 \
    AC_HOST=0.0.0.0 \
    AC_DB_PATH=/app/data/balance_history.sqlite3

WORKDIR /app
COPY app.py /app/app.py
RUN mkdir -p /app/data

EXPOSE 8765
HEALTHCHECK --interval=60s --timeout=10s --start-period=20s --retries=3 \
  CMD-SHELL python -c "import json, os, urllib.request; port=os.environ.get('PORT') or os.environ.get('AC_PORT') or '8765'; data=json.load(urllib.request.urlopen(f'http://127.0.0.1:{port}/healthz', timeout=5)); raise SystemExit(0 if data.get('ok') else 1)"

CMD ["python", "app.py"]
