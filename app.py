#!/usr/bin/env python3
"""Local web app for TCU Jieren Dorm A/C balance tracking.

Defaults to room B108, Female Dorm (SEX=0). Uses only the Python standard
library so Pearl can run it without installing packages.
"""

from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REMOTE_URL = "http://203.72.75.10:808/Dormitory/GetRoomInfoByID"


def load_env_file(path: str) -> None:
    """Load KEY=VALUE lines from a local .env file without extra packages.

    Existing process environment variables win over .env values.
    """
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key, value = stripped.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


load_env_file(os.path.join(BASE_DIR, ".env"))


def default_db_path(base_dir: str = BASE_DIR) -> str:
    return os.path.join(base_dir, "data", "balance_history.sqlite3")


def runtime_config(env: dict | None = None, base_dir: str = BASE_DIR) -> dict:
    env = env or os.environ
    is_railway = bool(env.get("RAILWAY_ENVIRONMENT") or env.get("RAILWAY_PROJECT_ID") or env.get("RAILWAY_SERVICE_ID"))
    supabase_url = env.get("AC_SUPABASE_URL") or env.get("SUPABASE_URL") or ""
    supabase_key = (
        env.get("AC_SUPABASE_KEY")
        or env.get("SUPABASE_SERVICE_ROLE_KEY")
        or env.get("SUPABASE_ANON_KEY")
        or env.get("SUPABASE_PUBLISHABLE_KEY")
        or env.get("VITE_SUPABASE_ANON_KEY")
        or ""
    )
    storage = env.get("AC_STORAGE")
    if storage is None:
        # Railway's filesystem is ephemeral. Defaulting to SQLite there creates
        # an apparently-working deployment with an empty, disposable database.
        # Make hosted deployments use Supabase unless explicitly overridden.
        storage = "supabase" if is_railway else "sqlite"
    host = env.get("AC_HOST") or ("0.0.0.0" if is_railway else "127.0.0.1")
    port = env.get("PORT") if is_railway and env.get("PORT") else env.get("AC_PORT", "8765")
    return {
        "room_id": env.get("AC_ROOM_ID", "B108"),
        "sex": env.get("AC_SEX", "0"),  # 0=female, 1=male
        "poll_seconds": int(env.get("AC_POLL_SECONDS", "300")),
        "host": host,
        "port": int(port),
        "db_path": env.get("AC_DB_PATH", default_db_path(base_dir)),
        "storage": storage.strip().lower(),
        "supabase_url": supabase_url,
        "supabase_key": supabase_key,
        "supabase_table": env.get("AC_SUPABASE_TABLE", "ac_balance"),
    }


CONFIG = runtime_config()
ROOM_ID = CONFIG["room_id"]
SEX = CONFIG["sex"]
POLL_SECONDS = CONFIG["poll_seconds"]
DEFAULT_DB_PATH = CONFIG["db_path"]

BALANCE_RE = re.compile(r"(-?\d+(?:\.\d+)?)")


def parse_balance_text(text: str) -> float:
    """Extract numeric NTD balance from the dorm endpoint's plain text."""
    match = BALANCE_RE.search(text or "")
    if not match:
        raise ValueError(f"No numeric balance found in response: {text!r}")
    return float(match.group(1))


def fetch_room_balance(room_id: str = ROOM_ID, sex: str = SEX, timeout: int = 10) -> tuple[float, str]:
    """Fetch current room balance from the public dorm endpoint."""
    query = urllib.parse.urlencode({"ID": room_id, "SEX": sex})
    request = urllib.request.Request(
        f"{REMOTE_URL}?{query}",
        headers={"User-Agent": "local-ac-balance-monitor/1.0"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read().decode("utf-8", errors="replace").strip()
    return parse_balance_text(raw), raw


def calculate_used(samples: list[dict], now_ts: float, period_seconds: int) -> float | None:
    """Return money used over a period using the newest sample and latest sample <= target.

    If balance increased, assume top-up occurred and report zero usage instead of a negative number.
    """
    if not samples:
        return None
    ordered = sorted(samples, key=lambda row: row["ts"])
    latest = ordered[-1]
    target_ts = now_ts - period_seconds
    baseline = None
    for row in ordered:
        if row["ts"] <= target_ts:
            baseline = row
        else:
            break
    if baseline is None:
        return None
    used = float(baseline["balance"]) - float(latest["balance"])
    return round(max(0.0, used), 2)


def calculate_rate_per_hour(samples: list[dict], now_ts: float, period_seconds: int) -> float | None:
    """Return hourly usage rate for a requested period.

    Example: over the last hour, this is the last-hour usage expressed as 元/hr.
    """
    used = calculate_used(samples, now_ts, period_seconds)
    if used is None:
        return None
    hours = period_seconds / 3600
    if hours <= 0:
        return None
    return round(used / hours, 2)


GRAPH_WINDOW_SECONDS = {
    "6h": 6 * 3600,
    "12h": 12 * 3600,
    "24h": 24 * 3600,
    "all": None,
}
DEFAULT_GRAPH_WINDOW = "24h"


def parse_graph_window_seconds(value: str | None) -> tuple[str, int | None]:
    """Return the accepted graph-window key and its duration in seconds.

    The API accepts only the dashboard buttons' fixed ranges. Unknown values
    fall back to 24h instead of returning surprising amounts of history.
    """
    key = (value or DEFAULT_GRAPH_WINDOW).strip().lower()
    if key not in GRAPH_WINDOW_SECONDS:
        key = DEFAULT_GRAPH_WINDOW
    return key, GRAPH_WINDOW_SECONDS[key]


def calculate_daily_usage(samples: list[dict], date_text: str | None) -> dict:
    """Return money spent on one local calendar day.

    A balance drop is attributed to the day it was observed (`curr.ts`). The
    school endpoint exposes snapshots only, so exact spend seconds are not known.
    Top-ups and plateaus are not counted as spending.
    """
    if not date_text or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_text):
        return {"date": date_text or "", "used": 0.0, "drop_count": 0}

    ordered = sorted(samples, key=lambda row: row["ts"])
    used = 0.0
    drop_count = 0
    for prev, curr in zip(ordered, ordered[1:]):
        curr_day = time.strftime("%Y-%m-%d", time.localtime(float(curr["ts"])))
        if curr_day != date_text:
            continue
        delta = round(float(prev["balance"]) - float(curr["balance"]), 4)
        if delta > 0:
            used += delta
            drop_count += 1
    return {"date": date_text, "used": round(used, 2), "drop_count": drop_count}


def summarize_usage(samples: list[dict]) -> dict:
    """Infer usage drops, rate, and start/stop sessions from balance samples.

    The dorm endpoint exposes only current balance, so these are inferred from
    observed balance decreases. A decrease means money was used sometime between
    the previous sample and the current sample. An equal/increased sample closes
    the current inferred usage session.
    """
    ordered = sorted(samples, key=lambda row: row["ts"])
    total_used = 0.0
    drop_count = 0
    top_up_count = 0
    decrement_seconds = 0.0
    usage_points = []
    sessions = []
    active_session = None

    if not ordered:
        return {
            "total_used": 0.0,
            "drop_count": 0,
            "top_up_count": 0,
            "avg_minutes_per_0_5": None,
            "current_rate_per_hour": None,
            "on_rate_per_hour": None,
            "sessions": [],
            "usage_points": [],
        }

    cumulative_used = 0.0
    usage_points.append({"ts": ordered[0]["ts"], "used": 0.0})

    for prev, curr in zip(ordered, ordered[1:]):
        prev_balance = float(prev["balance"])
        curr_balance = float(curr["balance"])
        delta = round(prev_balance - curr_balance, 4)
        interval = max(0.0, float(curr["ts"]) - float(prev["ts"]))

        if delta > 0:
            total_used += delta
            cumulative_used += delta
            drop_count += 1
            decrement_seconds += interval
            if active_session is None:
                active_session = {
                    "start_ts": curr["ts"],
                    "stop_ts": None,
                    "used": 0.0,
                    "duration_seconds": 0.0,
                    "duration_hours": 0.0,
                    "rate_per_hour": None,
                    "active": True,
                }
            active_session["used"] = round(float(active_session["used"]) + delta, 2)
            active_session["duration_seconds"] = float(active_session["duration_seconds"]) + interval
            active_session["duration_hours"] = round(float(active_session["duration_seconds"]) / 3600, 4)
            if float(active_session["duration_seconds"]) > 0:
                active_session["rate_per_hour"] = round(
                    float(active_session["used"]) / (float(active_session["duration_seconds"]) / 3600), 2
                )
        else:
            if delta < 0:
                top_up_count += 1
            if active_session is not None:
                active_session["stop_ts"] = curr["ts"]
                active_session["active"] = False
                sessions.append(active_session)
                active_session = None

        usage_points.append({"ts": curr["ts"], "used": round(cumulative_used, 2)})

    if active_session is not None:
        sessions.append(active_session)

    avg_minutes_per_half = None
    if total_used > 0 and decrement_seconds > 0:
        half_units = total_used / 0.5
        avg_minutes_per_half = round((decrement_seconds / half_units) / 60, 2)

    on_rate_per_hour = None
    if total_used > 0 and decrement_seconds > 0:
        on_rate_per_hour = round(total_used / (decrement_seconds / 3600), 2)

    return {
        "total_used": round(total_used, 2),
        "drop_count": drop_count,
        "top_up_count": top_up_count,
        "avg_minutes_per_0_5": avg_minutes_per_half,
        "current_rate_per_hour": on_rate_per_hour,
        "on_rate_per_hour": on_rate_per_hour,
        "sessions": sessions[-20:],
        "usage_points": usage_points,
    }


class BalanceStore:
    def __init__(self, db_path: str = DEFAULT_DB_PATH):
        self.db_path = db_path
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS samples (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ts REAL NOT NULL,
                        balance REAL NOT NULL,
                        raw_text TEXT NOT NULL
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts)")

    def add_sample(self, ts: float, balance: float, raw_text: str) -> None:
        with self._lock, closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    "INSERT INTO samples (ts, balance, raw_text) VALUES (?, ?, ?)",
                    (float(ts), float(balance), raw_text),
                )

    def get_history(self, since_ts: float = 0) -> list[dict]:
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT ts, balance, raw_text FROM samples WHERE ts >= ? ORDER BY ts ASC",
                (float(since_ts),),
            ).fetchall()
        return [dict(row) for row in rows]

    def latest(self) -> dict | None:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT ts, balance, raw_text FROM samples ORDER BY ts DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None


class SupabaseBalanceStore:
    def __init__(
        self,
        supabase_url: str,
        api_key: str,
        table: str = "ac_balance",
        room_id: str = ROOM_ID,
        sex: str = SEX,
        timeout: int = 20,
    ):
        if not supabase_url or not api_key:
            raise ValueError("Supabase storage requires AC_SUPABASE_URL and AC_SUPABASE_KEY")
        self.supabase_url = supabase_url.rstrip("/")
        self.api_key = api_key
        self.table = table
        self.room_id = room_id
        self.sex = sex
        self.timeout = timeout

    @property
    def endpoint(self) -> str:
        return f"{self.supabase_url}/rest/v1/{urllib.parse.quote(self.table, safe='')}"

    def _headers(self, extra: dict | None = None) -> dict:
        headers = {
            "apikey": self.api_key,
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if extra:
            headers.update(extra)
        return headers

    def _request(self, method: str, query: dict | None = None, payload: dict | None = None, extra_headers: dict | None = None):
        url = self.endpoint
        if query:
            url = f"{url}?{urllib.parse.urlencode(query)}"
        body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(url, data=body, headers=self._headers(extra_headers), method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            message = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Supabase {method} {self.table} failed: HTTP {exc.code} {message}") from exc
        if not raw:
            return None
        return json.loads(raw)

    def add_sample(self, ts: float, balance: float, raw_text: str) -> None:
        payload = {
            "room_id": self.room_id,
            "sex": self.sex,
            "ts": int(float(ts)),
            "balance": float(balance),
            "raw_text": raw_text,
        }
        self._request("POST", payload=payload, extra_headers={"Prefer": "return=minimal"})

    def get_history(self, since_ts: float = 0) -> list[dict]:
        query = {
            "select": "ts,balance,raw_text",
            "room_id": f"eq.{self.room_id}",
            "sex": f"eq.{self.sex}",
            "ts": f"gte.{int(float(since_ts))}",
            "order": "ts.asc",
        }
        rows = self._request("GET", query=query) or []
        return [
            {"ts": float(row["ts"]), "balance": float(row["balance"]), "raw_text": row.get("raw_text", "")}
            for row in rows
        ]

    def latest(self) -> dict | None:
        query = {
            "select": "ts,balance,raw_text",
            "room_id": f"eq.{self.room_id}",
            "sex": f"eq.{self.sex}",
            "order": "ts.desc",
            "limit": "1",
        }
        rows = self._request("GET", query=query) or []
        if not rows:
            return None
        row = rows[0]
        return {"ts": float(row["ts"]), "balance": float(row["balance"]), "raw_text": row.get("raw_text", "")}


def create_store(config: dict):
    storage = config.get("storage", "sqlite")
    if storage == "supabase":
        return SupabaseBalanceStore(
            config.get("supabase_url", ""),
            config.get("supabase_key", ""),
            table=config.get("supabase_table", "ac_balance"),
            room_id=config.get("room_id", ROOM_ID),
            sex=config.get("sex", SEX),
        )
    if storage != "sqlite":
        raise ValueError(f"Unsupported AC_STORAGE={storage!r}; use sqlite or supabase")
    return BalanceStore(config.get("db_path", DEFAULT_DB_PATH))


def sync_sqlite_to_supabase(config: dict) -> int:
    """Copy local SQLite samples into Supabase.

    Use after running supabase_ac_balance_setup.sql and setting AC_SUPABASE_*.
    """
    local_store = BalanceStore(config.get("db_path", DEFAULT_DB_PATH))
    remote_store = SupabaseBalanceStore(
        config.get("supabase_url", ""),
        config.get("supabase_key", ""),
        table=config.get("supabase_table", "ac_balance"),
        room_id=config.get("room_id", ROOM_ID),
        sex=config.get("sex", SEX),
    )
    count = 0
    for row in local_store.get_history(0):
        remote_store.add_sample(row["ts"], row["balance"], row["raw_text"])
        count += 1
    return count


class Poller:
    def __init__(
        self,
        store: BalanceStore,
        fetcher: Callable[[], tuple[float, str]] | None = None,
        poll_seconds: int = POLL_SECONDS,
    ):
        self.store = store
        self.fetcher = fetcher or fetch_room_balance
        self.poll_seconds = poll_seconds
        self.last_error: str | None = None
        self.last_poll_ts: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def poll_once(self) -> dict:
        now = time.time()
        balance, raw = self.fetcher()
        self.store.add_sample(now, balance, raw)
        self.last_error = None
        self.last_poll_ts = now
        return {"ts": now, "balance": balance, "raw_text": raw}

    def safe_poll_once(self) -> None:
        try:
            self.poll_once()
        except Exception as exc:  # noqa: BLE001 - exposed in local status API
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.last_poll_ts = time.time()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, name="balance-poller", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def _run(self) -> None:
        self.safe_poll_once()
        while not self._stop.wait(self.poll_seconds):
            self.safe_poll_once()


HTML = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>B108 Female Dorm A/C Balance</title>
  <style>
    :root { color-scheme: dark; font-family: Inter, Segoe UI, system-ui, sans-serif; }
    body { margin: 0; background: #0b1020; color: #e8eefc; }
    main { width: min(1180px, calc(100vw - 32px)); margin: 24px auto 48px; }
    h1 { margin: 0 0 8px; font-size: clamp(26px, 4vw, 44px); letter-spacing: -0.04em; }
    .muted { color: #94a3b8; }
    .cards { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; margin: 24px 0; }
    .card { background: linear-gradient(180deg, #172033, #111827); border: 1px solid #27364f; border-radius: 18px; padding: 18px; box-shadow: 0 12px 36px rgb(0 0 0 / 0.25); }
    .label { color: #9fb0ca; font-size: 14px; }
    .value { font-size: clamp(24px, 3vw, 42px); font-weight: 800; margin-top: 8px; letter-spacing: -0.04em; }
    .unit { font-size: 16px; color: #94a3b8; margin-left: 4px; }
    .panel { background: #0f172a; border: 1px solid #263247; border-radius: 20px; padding: 18px; margin-bottom: 18px; }
    svg { width: 100%; height: 420px; display: block; overflow: visible; }
    .chart-bg { fill: #0b1222; stroke: #223049; stroke-width: 1; rx: 14; }
    .axis { stroke: #475569; stroke-width: 1.4; }
    .grid { stroke: #263247; stroke-width: 1; stroke-dasharray: 4 6; }
    .tick { fill: #a8b7d0; font-size: 13px; }
    .chartRange { fill: #93a4bd; font-size: 13px; }
    .chartLabel { fill: #e8eefc; font-size: 14px; font-weight: 700; }
    .line { fill: none; stroke: #38bdf8; stroke-width: 4; stroke-linecap: round; stroke-linejoin: round; }
    .usageLine { fill: none; stroke: #f59e0b; stroke-width: 4; stroke-linecap: round; stroke-linejoin: round; }
    .area { opacity: 0.18; }
    .dot { fill: #0b1020; stroke: #38bdf8; stroke-width: 2.5; }
    .usageDot { fill: #0b1020; stroke: #f59e0b; stroke-width: 2.5; }
    .latestPoint { fill: #ffffff; stroke-width: 4; }
    .hoverPoint { fill: transparent; stroke: transparent; cursor: crosshair; }
    .tooltipBox { fill: #020617; stroke: #64748b; stroke-width: 1.2; opacity: 0.96; }
    .tooltipText { fill: #e8eefc; font-size: 13px; font-weight: 650; }
    .status { margin-top: 14px; font-size: 14px; color: #9fb0ca; white-space: pre-wrap; }
    .toolbar { display:flex; justify-content:space-between; gap:12px; align-items:center; margin-bottom:10px; flex-wrap:wrap; }
    .graphFilters { display:flex; gap:8px; flex-wrap:wrap; align-items:center; }
    .rangeButton { background:#172033; border:1px solid #334155; color:#cbd5e1; padding:8px 11px; border-radius:999px; }
    .rangeButton:hover { background:#1e293b; }
    .rangeButton.active { background:#38bdf8; border-color:#38bdf8; color:#04111f; }
    .queryRow { display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin-top:12px; }
    input[type="date"] { background:#0b1222; color:#e8eefc; border:1px solid #334155; border-radius:12px; padding:10px 12px; font-weight:700; }
    .resultBox { margin-top:12px; color:#e8eefc; font-size:18px; font-weight:800; }
    button { background: #2563eb; color: white; border: 0; border-radius: 12px; padding: 10px 14px; cursor: pointer; font-weight: 700; }
    button:hover { background: #1d4ed8; }
    table { width: 100%; border-collapse: collapse; font-size: 14px; }
    th, td { padding: 10px 8px; border-bottom: 1px solid #263247; text-align: left; }
    th { color: #9fb0ca; font-weight: 600; }
    .pill { display:inline-block; padding: 3px 8px; border-radius: 999px; background:#1e3a8a; color:#bfdbfe; font-size: 12px; }
    .warn { color:#fbbf24; }
    @media (max-width: 900px) { .cards { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
    @media (max-width: 600px) { .cards { grid-template-columns: 1fr; } svg { height: 300px; } }
  </style>
</head>
<body>
<main>
  <h1>B108 Female Dorm A/C Balance</h1>
  <div class="muted">Room B108 · Female Dorm · local collector polls every 5 minutes and keeps a selectable time-range dashboard.</div>

  <section class="cards">
    <div class="card"><div class="label">Current balance</div><div class="value" id="current">--</div></div>
    <div class="card"><div class="label">Used in the last hour</div><div class="value" id="used1h">--</div></div>
    <div class="card"><div class="label">Used in 1 day</div><div class="value" id="used1d">--</div></div>
    <div class="card"><div class="label">Used in 1 week</div><div class="value" id="used1w">--</div></div>
    <div class="card"><div class="label">Total used in saved history</div><div class="value" id="totalUsed">--</div></div>
    <div class="card"><div class="label">Average interval</div><div class="value" id="halfInterval">--</div></div>
    <div class="card"><div class="label">Rate of usage</div><div class="value" id="rateHour">--</div></div>
    <div class="card"><div class="label">Detected drops / top-ups</div><div class="value" id="dropsTopups">--</div></div>
  </section>

  <section class="panel">
    <div><strong>Daily spending query</strong><div class="muted">Pick a date to calculate how much balance dropped on that local day. Top-ups and plateaus are ignored.</div></div>
    <div class="queryRow">
      <input id="dailyUsageDate" type="date" aria-label="Daily usage date">
      <button id="dailyUsageButton">Query date</button>
    </div>
    <div class="resultBox" id="dailyUsageResult">Pick a date to query spending.</div>
  </section>

  <section class="panel">
    <div class="toolbar">
      <div><strong>Balance history</strong><div class="muted">Choose how much saved history to show in both graphs.</div></div>
      <div class="graphFilters" aria-label="Graph time range">
        <button class="rangeButton" data-graph-window="6h">Last 6h</button>
        <button class="rangeButton" data-graph-window="12h">Last 12h</button>
        <button class="rangeButton" data-graph-window="24h">Last 24h</button>
        <button class="rangeButton" data-graph-window="all">All time</button>
        <button id="refresh">Refresh now</button>
      </div>
    </div>
    <svg id="balanceChart" viewBox="0 0 1000 420" role="img" aria-label="A/C balance chart"></svg>
  </section>

  <section class="panel">
    <div><strong>Cumulative money used</strong><div class="muted">Derived from balance drops. Top-ups are ignored as usage.</div></div>
    <svg id="usageChart" viewBox="0 0 1000 420" role="img" aria-label="A/C cumulative usage chart"></svg>
  </section>

  <section class="panel">
    <div><strong>Inferred AC usage sessions</strong><div class="muted">Start/stop times are inferred: a balance drop means usage happened between two polls, not at an exact second.</div></div>
    <div id="sessions"></div>
    <div class="status" id="status">Loading...</div>
  </section>
</main>

<script>
const moneyHtml = (value) => value === null || value === undefined ? '<span class="unit">Need history</span>' : `${Number(value).toFixed(1)}<span class="unit">元</span>`;
const fmtTime = (ts) => ts ? new Date(ts * 1000).toLocaleString() : '--';
const safe = (v, fallback='--') => v === null || v === undefined ? fallback : v;
const graphWindowLabels = { '6h': 'Last 6h', '12h': 'Last 12h', '24h': 'Last 24h', all: 'All time' };
let graphWindow = localStorage.getItem('ac_graph_window') || '24h';
if (!graphWindowLabels[graphWindow]) graphWindow = '24h';

function renderGraphWindowButtons() {
  document.querySelectorAll('[data-graph-window]').forEach((button) => {
    const active = button.dataset.graphWindow === graphWindow;
    button.classList.toggle('active', active);
    button.setAttribute('aria-pressed', active ? 'true' : 'false');
  });
}

async function load(force=false) {
  const params = new URLSearchParams({ graph_window: graphWindow });
  if (force) params.set('refresh', '1');
  const res = await fetch(`/api/status?${params.toString()}`, { cache: 'no-store' });
  const data = await res.json();
  graphWindow = data.graph_window || graphWindow;
  renderGraphWindowButtons();
  const summary = data.usage_summary || {};
  const graphSummary = data.graph_usage_summary || summary;
  document.getElementById('current').innerHTML = data.latest ? moneyHtml(data.latest.balance) : '--';
  document.getElementById('used1h').innerHTML = moneyHtml(data.used_1h);
  document.getElementById('used1d').innerHTML = moneyHtml(data.used_1d);
  document.getElementById('used1w').innerHTML = moneyHtml(data.used_1w);
  document.getElementById('totalUsed').innerHTML = moneyHtml(summary.total_used);
  document.getElementById('halfInterval').innerHTML = summary.avg_minutes_per_0_5 ? `${Number(summary.avg_minutes_per_0_5).toFixed(1)}<span class="unit">min / 0.5元</span>` : '<span class="unit">Need drops</span>';
  document.getElementById('rateHour').innerHTML = summary.current_rate_per_hour !== null && summary.current_rate_per_hour !== undefined ? `The rate per hour is<br>${Number(summary.current_rate_per_hour).toFixed(2)}<span class="unit">元/hr</span><br><span class="unit">AC-on periods only</span>` : '<span class="unit">Need balance drops</span>';
  document.getElementById('dropsTopups').innerHTML = `${safe(summary.drop_count, 0)}<span class="unit">drops</span> / ${safe(summary.top_up_count, 0)}<span class="unit">top-ups</span>`;
  drawLineChart('balanceChart', data.history || [], 'balance', 'line', 'dot', `No balance samples in ${graphWindowLabels[graphWindow] || graphWindow}`);
  drawLineChart('usageChart', graphSummary.usage_points || [], 'used', 'usageLine', 'usageDot', `No usage detected in ${graphWindowLabels[graphWindow] || graphWindow}`);
  renderSessions(summary.sessions || []);
  const latestText = data.latest ? `Latest sample: ${fmtTime(data.latest.ts)} · ${data.latest.raw_text}` : 'No samples yet';
  const errorText = data.last_error ? `\nFetch error: ${data.last_error}` : '';
  document.getElementById('status').textContent = `${latestText}\nGraph range: ${graphWindowLabels[graphWindow] || graphWindow} · samples in graph: ${(data.history || []).length}\nInference rule: plateaus are treated as AC off; balance decreases are treated as AC on. Rate/hour uses only decreasing AC-on intervals, so off/plateau time is excluded.${errorText}`;
}

async function queryDailyUsage() {
  const input = document.getElementById('dailyUsageDate');
  const result = document.getElementById('dailyUsageResult');
  const date = input.value;
  if (!date) {
    result.textContent = 'Pick a date first.';
    return;
  }
  result.textContent = 'Loading...';
  try {
    const res = await fetch(`/api/daily-usage?date=${encodeURIComponent(date)}`, { cache: 'no-store' });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'query failed');
    result.innerHTML = `${data.date}: ${Number(data.used).toFixed(1)}<span class="unit">元 spent</span> · ${data.drop_count}<span class="unit">drops</span>`;
  } catch (err) {
    result.textContent = `Could not query date: ${err.message}`;
  }
}

function compressChartPoints(points, yKey) {
  if (points.length <= 2) return points.slice();
  const compressed = [points[0]];
  for (let i = 1; i < points.length - 1; i++) {
    const prevVal = Number(points[i - 1][yKey]);
    const currVal = Number(points[i][yKey]);
    const nextVal = Number(points[i + 1][yKey]);
    const lastKept = compressed[compressed.length - 1];
    // Keep value changes and the final point before a plateau ends.
    // Drop middle points where the value is identical to both neighbours.
    if (currVal !== prevVal || currVal !== nextVal) {
      if (points[i].ts !== lastKept.ts) compressed.push(points[i]);
    }
  }
  const last = points[points.length - 1];
  if (compressed[compressed.length - 1].ts !== last.ts) compressed.push(last);
  return compressed;
}

function showChartTooltip(tooltip, point, x, y, yKey, color) {
  const boxX = Math.min(760, Math.max(90, x + 14));
  const boxY = Math.max(48, y - 54);
  tooltip.setAttribute('visibility', 'visible');
  tooltip.querySelector('rect').setAttribute('x', boxX);
  tooltip.querySelector('rect').setAttribute('y', boxY);
  tooltip.querySelector('rect').setAttribute('stroke', color);
  const lines = tooltip.querySelectorAll('text');
  lines[0].setAttribute('x', boxX + 12);
  lines[0].setAttribute('y', boxY + 22);
  lines[0].textContent = fmtTime(point.ts);
  lines[1].setAttribute('x', boxX + 12);
  lines[1].setAttribute('y', boxY + 42);
  lines[1].textContent = `${yKey === 'used' ? 'Used' : 'Balance'}: ${Number(point[yKey]).toFixed(1)}元`;
}

function hideChartTooltip(tooltip) {
  tooltip.setAttribute('visibility', 'hidden');
}

function drawLineChart(svgId, rawPoints, yKey, lineClass, dotClass, emptyText) {
  const svg = document.getElementById(svgId);
  svg.innerHTML = '';
  const W = 1000, H = 420, L = 82, R = 88, T = 36, B = 78;
  const plotW = W - L - R, plotH = H - T - B;
  const color = lineClass === 'usageLine' ? '#f59e0b' : '#38bdf8';
  const areaId = `${svgId}-area-gradient`;
  const fmtAxisTime = (ts) => new Date(ts * 1000).toLocaleString([], {month:'numeric', day:'numeric', hour:'2-digit', minute:'2-digit'});
  function el(name, attrs, parent=svg) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', name);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    parent.appendChild(node);
    return node;
  }

  const defs = el('defs', {});
  const gradient = el('linearGradient', {id: areaId, x1:0, y1:0, x2:0, y2:1}, defs);
  el('stop', {offset:'0%', 'stop-color':color, 'stop-opacity':'0.55'}, gradient);
  el('stop', {offset:'100%', 'stop-color':color, 'stop-opacity':'0.02'}, gradient);

  el('rect', {x:L, y:T, width:plotW, height:plotH, rx:14, class:'chart-bg'});
  el('text', {x:L, y:22, class:'chartLabel'}).textContent = yKey === 'used' ? 'Cumulative money used' : 'Balance over time';
  el('text', {x:W-R, y:22, class:'chartRange', 'text-anchor':'end'}).textContent = 'Hover points for exact data';
  el('text', {x:18, y:T + plotH / 2, class:'chartRange', transform:`rotate(-90 18 ${T + plotH / 2})`, 'text-anchor':'middle'}).textContent = 'y-axis unit: 元';

  if (!rawPoints.length) {
    el('text', {x:W/2, y:H/2, fill:'#94a3b8', 'text-anchor':'middle', 'font-size':'16'}).textContent = emptyText;
    return;
  }

  const points = compressChartPoints(rawPoints, yKey);
  const minTs = Math.min(...rawPoints.map(p => p.ts));
  const maxTs = Math.max(...rawPoints.map(p => p.ts));
  const values = rawPoints.map(p => Number(p[yKey]));
  const minVal = Math.min(...values);
  const maxVal = Math.max(...values);
  const pad = Math.max(0.5, (maxVal - minVal) * 0.14);
  const yMin = yKey === 'used' ? 0 : Math.max(0, Math.floor((minVal - pad) * 2) / 2);
  const yMax = Math.ceil((maxVal + pad) * 2) / 2;
  const xScale = ts => L + ((ts - minTs) / Math.max(1, maxTs - minTs)) * plotW;
  const yScale = val => T + (1 - ((val - yMin) / Math.max(0.01, yMax - yMin))) * plotH;

  const yTicks = 6;
  for (let i = 0; i < yTicks; i++) {
    const ratio = i / (yTicks - 1);
    const val = yMax - ((yMax - yMin) * ratio);
    const y = T + (plotH * ratio);
    el('line', {x1:L, y1:y, x2:W-R, y2:y, class:'grid'});
    el('text', {x:L-12, y:y+4, class:'tick', 'text-anchor':'end'}).textContent = val.toFixed(1);
  }

  const xTicks = 5;
  for (let i = 0; i < xTicks; i++) {
    const ratio = i / (xTicks - 1);
    const ts = minTs + (maxTs - minTs) * ratio;
    const x = L + plotW * ratio;
    el('line', {x1:x, y1:T, x2:x, y2:H-B, class:'grid'});
    el('text', {x, y:H-38, class:'tick', 'text-anchor':'middle'}).textContent = fmtAxisTime(ts);
  }

  el('line', {x1:L, y1:T, x2:L, y2:H-B, class:'axis'});
  el('line', {x1:L, y1:H-B, x2:W-R, y2:H-B, class:'axis'});

  const linePath = points.map((p, i) => `${i ? 'L' : 'M'} ${xScale(p.ts).toFixed(2)} ${yScale(Number(p[yKey])).toFixed(2)}`).join(' ');
  const first = points[0], last = points[points.length - 1];
  const areaPath = `${linePath} L ${xScale(last.ts).toFixed(2)} ${H-B} L ${xScale(first.ts).toFixed(2)} ${H-B} Z`;
  el('path', {d:areaPath, fill:`url(#${areaId})`, class:'area'});
  el('path', {d:linePath, class:lineClass});

  const tooltip = el('g', {visibility:'hidden', 'pointer-events':'none'});
  el('rect', {width:190, height:54, rx:10, class:'tooltipBox'}, tooltip);
  el('text', {class:'tooltipText'}, tooltip);
  el('text', {class:'tooltipText'}, tooltip);

  const markerEvery = Math.max(1, Math.ceil(points.length / 24));
  points.forEach((p, i) => {
    const x = xScale(p.ts);
    const y = yScale(Number(p[yKey]));
    const showMarker = i === 0 || i === points.length - 1 || i % markerEvery === 0;
    if (showMarker) {
      const marker = el('circle', {cx:x, cy:y, r:i === points.length - 1 ? 6 : 3.5, class:i === points.length - 1 ? `${dotClass} latestPoint` : dotClass, stroke:color});
      const title = el('title', {}, marker);
      title.textContent = `${fmtTime(p.ts)}\n${yKey === 'used' ? 'Used' : 'Balance'}: ${Number(p[yKey]).toFixed(1)}元`;
    }
    const hit = el('circle', {cx:x, cy:y, r:12, class:'hoverPoint'});
    hit.addEventListener('mouseenter', () => showChartTooltip(tooltip, p, x, y, yKey, color));
    hit.addEventListener('mousemove', () => showChartTooltip(tooltip, p, x, y, yKey, color));
    hit.addEventListener('mouseleave', () => hideChartTooltip(tooltip));
  });

  const latestX = xScale(last.ts);
  const latestY = yScale(Number(last[yKey]));
  el('line', {x1:latestX, y1:T, x2:latestX, y2:H-B, stroke:color, 'stroke-width':1.2, 'stroke-dasharray':'5 6', opacity:0.75});
  el('text', {x:Math.min(W-R, latestX + 10), y:Math.max(T + 16, latestY - 12), class:'chartLabel'}).textContent = `Latest value: ${Number(last[yKey]).toFixed(1)}元`;
  el('text', {x:L, y:H-12, class:'chartRange'}).textContent = `Range: ${minVal.toFixed(1)}–${maxVal.toFixed(1)}元 · ${rawPoints.length} samples · ${points.length} plotted`;
}

function renderSessions(sessions) {
  const target = document.getElementById('sessions');
  if (!sessions.length) {
    target.innerHTML = '<p class="muted">No usage sessions detected yet. The balance has not dropped in the saved window.</p>';
    return;
  }
  const rows = sessions.slice().reverse().map(s => {
    const status = s.active ? '<span class="pill">active / not stopped yet</span>' : '<span class="pill">stopped</span>';
    const hours = s.duration_hours === null || s.duration_hours === undefined ? '--' : Number(s.duration_hours).toFixed(3);
    const rate = s.rate_per_hour === null || s.rate_per_hour === undefined ? '--' : `${Number(s.rate_per_hour).toFixed(2)} 元/hr`;
    return `<tr><td>${fmtTime(s.start_ts)}</td><td>${s.stop_ts ? fmtTime(s.stop_ts) : '<span class="warn">not observed yet</span>'}</td><td>${Number(s.used).toFixed(1)} 元</td><td>${hours}</td><td>${rate}</td><td>${status}</td></tr>`;
  }).join('');
  target.innerHTML = `<table><thead><tr><th>Session start</th><th>Session end</th><th>Total money used</th><th>Hours</th><th>Money/hour</th><th>Status</th></tr></thead><tbody>${rows}</tbody></table>`;
}

function todayDateInputValue() {
  const now = new Date();
  const year = now.getFullYear();
  const month = String(now.getMonth() + 1).padStart(2, '0');
  const day = String(now.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
}

document.querySelectorAll('[data-graph-window]').forEach((button) => {
  button.addEventListener('click', () => {
    graphWindow = button.dataset.graphWindow || '24h';
    localStorage.setItem('ac_graph_window', graphWindow);
    renderGraphWindowButtons();
    load(false);
  });
});
const dailyUsageDate = document.getElementById('dailyUsageDate');
dailyUsageDate.value = todayDateInputValue();
document.getElementById('dailyUsageButton').addEventListener('click', queryDailyUsage);
dailyUsageDate.addEventListener('keydown', (event) => {
  if (event.key === 'Enter') queryDailyUsage();
});
document.getElementById('refresh').addEventListener('click', () => load(true));
renderGraphWindowButtons();
queryDailyUsage();
load();
setInterval(load, 300000);
</script>
</body>
</html>
"""


def json_response(handler: BaseHTTPRequestHandler, payload: dict, status: int = 200) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def html_response(handler: BaseHTTPRequestHandler, body_text: str) -> None:
    body = body_text.encode("utf-8")
    handler.send_response(200)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def make_handler(store: BalanceStore, poller: Poller, config: dict | None = None):
    config = config or CONFIG

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            # Keep the local API alive even if this process was launched from
            # a terminal/session whose stdout later disappeared.
            return

        def do_GET(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
            parsed = urllib.parse.urlparse(self.path)
            params = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/":
                html_response(self, HTML)
                return
            if parsed.path == "/healthz":
                json_response(
                    self,
                    {
                        "ok": True,
                        "storage": config.get("storage"),
                        "supabase_configured": bool(config.get("supabase_url") and config.get("supabase_key")),
                        "last_error": poller.last_error,
                    },
                )
                return
            if parsed.path == "/api/status":
                if params.get("refresh") == ["1"]:
                    poller.safe_poll_once()
                now = time.time()
                graph_window, graph_seconds = parse_graph_window_seconds(params.get("graph_window", [None])[0])
                graph_since = 0 if graph_seconds is None else now - graph_seconds
                graph_history = store.get_history(graph_since)
                all_history = store.get_history(0)
                usage_summary = summarize_usage(all_history)
                graph_usage_summary = summarize_usage(graph_history)
                payload = {
                    "room": ROOM_ID,
                    "sex": SEX,
                    "latest": store.latest(),
                    "history": graph_history,
                    "graph_window": graph_window,
                    "graph_usage_summary": graph_usage_summary,
                    "used_1h": calculate_used(all_history, now, 3600),
                    "used_1d": calculate_used(all_history, now, 24 * 3600),
                    "used_1w": calculate_used(all_history, now, 7 * 24 * 3600),
                    "rate_1h": calculate_rate_per_hour(all_history, now, 3600),
                    "usage_summary": usage_summary,
                    "storage": config.get("storage"),
                    "supabase_configured": bool(config.get("supabase_url") and config.get("supabase_key")),
                    "history_count": len(all_history),
                    "last_error": poller.last_error,
                    "last_poll_ts": poller.last_poll_ts,
                    "poll_seconds": poller.poll_seconds,
                }
                json_response(self, payload)
                return
            if parsed.path == "/api/history":
                since = float(params.get("since", [time.time() - 24 * 3600])[0])
                json_response(self, {"history": store.get_history(since)})
                return
            if parsed.path == "/api/daily-usage":
                date_text = params.get("date", [time.strftime("%Y-%m-%d", time.localtime())])[0]
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_text or ""):
                    json_response(self, {"error": "date must be YYYY-MM-DD"}, status=400)
                    return
                json_response(self, calculate_daily_usage(store.get_history(0), date_text))
                return
            json_response(self, {"error": "not found"}, status=404)

    return Handler


def run_server(host: str, port: int, db_path: str = DEFAULT_DB_PATH) -> ThreadingHTTPServer:
    config = runtime_config()
    config["db_path"] = db_path
    store = create_store(config)
    poller = Poller(store)
    poller.start()
    server = ThreadingHTTPServer((host, port), make_handler(store, poller, config))
    server.poller = poller  # type: ignore[attr-defined]
    return server


def main() -> None:
    config = runtime_config()
    parser = argparse.ArgumentParser(description="Local B108 Female Dorm A/C balance tracker")
    parser.add_argument("--host", default=config["host"])
    parser.add_argument("--port", type=int, default=config["port"])
    parser.add_argument("--db", default=config["db_path"])
    parser.add_argument("--sync-sqlite-to-supabase", action="store_true", help="copy local SQLite history into Supabase and exit")
    args = parser.parse_args()

    config["db_path"] = args.db
    if args.sync_sqlite_to_supabase:
        copied = sync_sqlite_to_supabase(config)
        print(f"Copied {copied} SQLite samples to Supabase table {config['supabase_table']}", flush=True)
        return

    server = run_server(args.host, args.port, args.db)
    print(f"Tracking room {ROOM_ID} female dorm balance at http://{args.host}:{args.port}", flush=True)
    print(f"History DB: {args.db}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        server.poller.stop()  # type: ignore[attr-defined]
        server.server_close()


if __name__ == "__main__":
    main()
