from io import BytesIO
import json
import os
import tempfile
import time
import unittest
from unittest.mock import patch

import app


class BalanceParsingTests(unittest.TestCase):
    def test_parse_balance_extracts_decimal_amount_from_chinese_response(self):
        self.assertEqual(app.parse_balance_text("剩餘金額: 13.5元"), 13.5)

    def test_parse_balance_rejects_missing_room_response(self):
        with self.assertRaises(ValueError):
            app.parse_balance_text("查無此房號")


class UsageCalculationTests(unittest.TestCase):
    def test_usage_uses_latest_balance_minus_nearest_prior_snapshot(self):
        now = 1_700_000_000
        samples = [
            {"ts": now - 4000, "balance": 90.0},
            {"ts": now - 3600, "balance": 87.5},
            {"ts": now, "balance": 80.0},
        ]
        self.assertEqual(app.calculate_used(samples, now, 3600), 7.5)

    def test_usage_is_none_when_not_enough_history(self):
        now = 1_700_000_000
        samples = [{"ts": now, "balance": 80.0}]
        self.assertIsNone(app.calculate_used(samples, now, 3600))

    def test_usage_never_goes_negative_after_top_up(self):
        now = 1_700_000_000
        samples = [
            {"ts": now - 3600, "balance": 10.0},
            {"ts": now, "balance": 100.0},
        ]
        self.assertEqual(app.calculate_used(samples, now, 3600), 0.0)


    def test_usage_rate_per_hour_uses_requested_period(self):
        now = 1_700_000_000
        samples = [
            {"ts": now - 3600, "balance": 100.0},
            {"ts": now, "balance": 98.5},
        ]
        self.assertEqual(app.calculate_rate_per_hour(samples, now, 3600), 1.5)

    def test_usage_rate_per_hour_is_none_without_enough_history(self):
        now = 1_700_000_000
        samples = [{"ts": now, "balance": 100.0}]
        self.assertIsNone(app.calculate_rate_per_hour(samples, now, 3600))


class UsageInferenceTests(unittest.TestCase):
    def test_usage_summary_estimates_half_unit_interval(self):
        samples = [
            {"ts": 0, "balance": 100.0},
            {"ts": 600, "balance": 99.5},
            {"ts": 1200, "balance": 99.0},
        ]
        summary = app.summarize_usage(samples)
        self.assertEqual(summary["total_used"], 1.0)
        self.assertEqual(summary["drop_count"], 2)
        self.assertEqual(summary["avg_minutes_per_0_5"], 10.0)
        self.assertEqual(summary["current_rate_per_hour"], 3.0)

    def test_usage_sessions_show_inferred_start_stop_and_active_state(self):
        samples = [
            {"ts": 0, "balance": 100.0},
            {"ts": 60, "balance": 100.0},
            {"ts": 120, "balance": 99.5},
            {"ts": 180, "balance": 99.0},
            {"ts": 240, "balance": 99.0},
            {"ts": 300, "balance": 98.5},
        ]
        summary = app.summarize_usage(samples)
        first = summary["sessions"][0]
        self.assertEqual(first["start_ts"], 120)
        self.assertEqual(first["stop_ts"], 240)
        self.assertEqual(first["used"], 1.0)
        self.assertEqual(first["duration_hours"], round(120 / 3600, 4))
        self.assertEqual(first["rate_per_hour"], 30.0)
        self.assertFalse(first["active"])
        second = summary["sessions"][1]
        self.assertEqual(second["start_ts"], 300)
        self.assertIsNone(second["stop_ts"])
        self.assertEqual(second["duration_hours"], round(60 / 3600, 4))
        self.assertEqual(second["rate_per_hour"], 30.0)
        self.assertTrue(second["active"])

    def test_usage_summary_ignores_top_ups_as_consumption(self):
        samples = [
            {"ts": 0, "balance": 10.0},
            {"ts": 60, "balance": 9.5},
            {"ts": 120, "balance": 100.0},
            {"ts": 180, "balance": 99.5},
        ]
        summary = app.summarize_usage(samples)
        self.assertEqual(summary["total_used"], 1.0)
        self.assertEqual(summary["top_up_count"], 1)
        self.assertEqual(len(summary["sessions"]), 2)

    def test_usage_rate_uses_only_ac_on_decreasing_intervals(self):
        samples = [
            {"ts": 0, "balance": 100.0},
            {"ts": 3600, "balance": 100.0},  # plateau/off, ignore for rate
            {"ts": 3660, "balance": 99.5},   # on for this 60s interval
            {"ts": 7200, "balance": 99.5},   # plateau/off, ignore for rate
            {"ts": 7260, "balance": 99.0},   # on for this 60s interval
        ]
        summary = app.summarize_usage(samples)
        self.assertEqual(summary["total_used"], 1.0)
        self.assertEqual(summary["current_rate_per_hour"], 30.0)
        self.assertEqual(summary["on_rate_per_hour"], 30.0)


class DailyUsageTests(unittest.TestCase):
    def test_calculate_daily_usage_attributes_drops_to_observed_local_day(self):
        samples = [
            {"ts": 1_700_000_000, "balance": 100.0},
            {"ts": 1_700_000_060, "balance": 99.5},
            {"ts": 1_700_086_400, "balance": 99.5},
            {"ts": 1_700_086_460, "balance": 98.0},
            {"ts": 1_700_086_520, "balance": 120.0},  # top-up, not spending
        ]
        first_day = time.strftime("%Y-%m-%d", time.localtime(1_700_000_060))
        second_day = time.strftime("%Y-%m-%d", time.localtime(1_700_086_460))
        self.assertEqual(app.calculate_daily_usage(samples, first_day)["used"], 0.5)
        self.assertEqual(app.calculate_daily_usage(samples, second_day)["used"], 1.5)

    def test_calculate_daily_usage_returns_zero_for_invalid_or_empty_date(self):
        samples = [{"ts": 1_700_000_000, "balance": 100.0}]
        self.assertEqual(app.calculate_daily_usage(samples, "2026-01-01")["used"], 0.0)
        self.assertEqual(app.calculate_daily_usage(samples, "bad-date")["used"], 0.0)


class DashboardCopyTests(unittest.TestCase):
    def test_dashboard_distinguishes_last_hour_usage_from_hourly_rate(self):
        self.assertIn("Used in the last hour", app.HTML)
        self.assertIn("Rate of usage", app.HTML)
        self.assertIn("The rate per hour is", app.HTML)
        self.assertIn("AC-on periods", app.HTML)
        self.assertIn("Session start", app.HTML)
        self.assertIn("Session end", app.HTML)
        self.assertIn("Total money used", app.HTML)
        self.assertIn("Hours", app.HTML)
        self.assertIn("Money/hour", app.HTML)
        self.assertIn("Latest value", app.HTML)
        self.assertIn("chartRange", app.HTML)
        self.assertIn("y-axis unit", app.HTML)
        self.assertIn("compressChartPoints", app.HTML)
        self.assertIn("showChartTooltip", app.HTML)
        self.assertIn("plotted", app.HTML)
        self.assertNotIn(">Used in 1 hour<", app.HTML)

    def test_dashboard_has_shared_graph_time_filter_controls(self):
        self.assertIn("data-graph-window=\"6h\"", app.HTML)
        self.assertIn("data-graph-window=\"12h\"", app.HTML)
        self.assertIn("data-graph-window=\"24h\"", app.HTML)
        self.assertIn("data-graph-window=\"all\"", app.HTML)
        self.assertIn("graphWindow", app.HTML)
        self.assertIn("graph_usage_summary", app.HTML)
        self.assertIn("new URLSearchParams({ graph_window: graphWindow })", app.HTML)
    def test_dashboard_has_daily_spending_query_controls(self):
        self.assertIn("id=\"dailyUsageDate\"", app.HTML)
        self.assertIn("id=\"dailyUsageResult\"", app.HTML)
        self.assertIn("queryDailyUsage", app.HTML)
        self.assertIn("/api/daily-usage", app.HTML)


class StaticPagesTests(unittest.TestCase):
    def test_github_pages_dashboard_reads_supabase_live_data(self):
        docs_index = os.path.join(os.path.dirname(os.path.dirname(__file__)), "docs", "index.html")
        with open(docs_index, "r", encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn("https://ymqtnmwoejsgdvamjivf.supabase.co/rest/v1/ac_balance", html)
        self.assertIn("sb_publishable_", html)
        self.assertIn("setInterval(loadSupabaseData, 300000)", html)
        self.assertIn("Daily spending query", html)
        self.assertIn("id=\"dailyUsageDate\"", html)
        self.assertIn("id=\"balanceChart\"", html)
        self.assertNotIn("service_role", html.lower())


class GraphWindowParsingTests(unittest.TestCase):
    def test_parse_graph_window_seconds_supports_requested_ranges(self):
        self.assertEqual(app.parse_graph_window_seconds("6h"), ("6h", 6 * 3600))
        self.assertEqual(app.parse_graph_window_seconds("12h"), ("12h", 12 * 3600))
        self.assertEqual(app.parse_graph_window_seconds("24h"), ("24h", 24 * 3600))
        self.assertEqual(app.parse_graph_window_seconds("all"), ("all", None))

    def test_parse_graph_window_seconds_defaults_to_24h_for_unknown_values(self):
        self.assertEqual(app.parse_graph_window_seconds("nonsense"), ("24h", 24 * 3600))
        self.assertEqual(app.parse_graph_window_seconds(None), ("24h", 24 * 3600))


class RuntimeConfigTests(unittest.TestCase):
    def test_default_db_path_lives_under_data_directory(self):
        path = app.default_db_path(base_dir="/tmp/ac-balance-app")
        self.assertEqual(path.replace("\\", "/"), "/tmp/ac-balance-app/data/balance_history.sqlite3")

    def test_runtime_config_uses_environment_overrides(self):
        env = {
            "AC_ROOM_ID": "C999",
            "AC_SEX": "1",
            "AC_POLL_SECONDS": "300",
            "AC_HOST": "0.0.0.0",
            "AC_PORT": "9999",
            "AC_DB_PATH": "/tmp/custom.sqlite3",
            "AC_STORAGE": "supabase",
            "AC_SUPABASE_URL": "https://example.supabase.co",
            "AC_SUPABASE_KEY": "secret-key",
            "AC_SUPABASE_TABLE": "ac_samples",
        }
        config = app.runtime_config(env=env, base_dir="/tmp/ac-balance-app")
        self.assertEqual(config["room_id"], "C999")
        self.assertEqual(config["sex"], "1")
        self.assertEqual(config["poll_seconds"], 300)
        self.assertEqual(config["host"], "0.0.0.0")
        self.assertEqual(config["port"], 9999)
        self.assertEqual(config["db_path"], "/tmp/custom.sqlite3")
        self.assertEqual(config["storage"], "supabase")
        self.assertEqual(config["supabase_url"], "https://example.supabase.co")
        self.assertEqual(config["supabase_key"], "secret-key")
        self.assertEqual(config["supabase_table"], "ac_samples")

    def test_runtime_config_uses_railway_port_over_docker_default_ac_port(self):
        env = {
            "RAILWAY_ENVIRONMENT": "production",
            "PORT": "4321",
            "AC_PORT": "8765",
        }
        config = app.runtime_config(env=env, base_dir="/tmp/ac-balance-app")
        self.assertEqual(config["host"], "0.0.0.0")
        self.assertEqual(config["port"], 4321)

    def test_runtime_config_defaults_railway_to_supabase_not_ephemeral_sqlite(self):
        env = {
            "RAILWAY_ENVIRONMENT": "production",
            "PORT": "4321",
        }
        config = app.runtime_config(env=env, base_dir="/tmp/ac-balance-app")
        self.assertEqual(config["storage"], "supabase")

    def test_runtime_config_allows_explicit_sqlite_override_on_railway(self):
        env = {
            "RAILWAY_ENVIRONMENT": "production",
            "PORT": "4321",
            "AC_STORAGE": "sqlite",
        }
        config = app.runtime_config(env=env, base_dir="/tmp/ac-balance-app")
        self.assertEqual(config["storage"], "sqlite")


class StoreTests(unittest.TestCase):
    def test_store_records_samples_and_returns_chronological_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "history.sqlite3")
            store = app.BalanceStore(db_path)
            store.add_sample(1000, 13.5, "剩餘金額: 13.5元")
            store.add_sample(900, 14.0, "剩餘金額: 14.0元")
            history = store.get_history(since_ts=0)
            self.assertEqual([row["balance"] for row in history], [14.0, 13.5])


class FakeHTTPResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class SupabaseStoreTests(unittest.TestCase):
    def test_create_store_returns_supabase_store_when_configured(self):
        store = app.create_store({
            "storage": "supabase",
            "db_path": ":memory:",
            "supabase_url": "https://example.supabase.co",
            "supabase_key": "secret-key",
            "room_id": "B108",
            "sex": "0",
        })
        self.assertIsInstance(store, app.SupabaseBalanceStore)
        self.assertEqual(store.table, "ac_balance")

    def test_supabase_store_uses_rest_api_for_insert_history_and_latest(self):
        requests = []

        def fake_urlopen(request, timeout=0):
            requests.append(request)
            url = request.full_url
            if request.get_method() == "POST":
                body = json.loads(request.data.decode("utf-8"))
                self.assertEqual(body["room_id"], "B108")
                self.assertEqual(body["sex"], "0")
                self.assertEqual(body["ts"], 123)
                self.assertEqual(body["balance"], 45.5)
                return FakeHTTPResponse({})
            if "limit=1" in url:
                return FakeHTTPResponse([{"ts": 124.0, "balance": 45.0, "raw_text": "剩餘金額: 45.0元"}])
            return FakeHTTPResponse([{"ts": 123.0, "balance": 45.5, "raw_text": "剩餘金額: 45.5元"}])

        store = app.SupabaseBalanceStore(
            "https://example.supabase.co",
            "secret-key",
            table="ac_samples",
            room_id="B108",
            sex="0",
        )
        with patch("app.urllib.request.urlopen", fake_urlopen):
            store.add_sample(123.45, 45.5, "剩餘金額: 45.5元")
            history = store.get_history(120)
            latest = store.latest()

        self.assertEqual(history, [{"ts": 123.0, "balance": 45.5, "raw_text": "剩餘金額: 45.5元"}])
        self.assertEqual(latest["balance"], 45.0)
        self.assertIn("/rest/v1/ac_samples", requests[0].full_url)
        self.assertIn("ts=gte.120", requests[1].full_url)
        self.assertIn("order=ts.asc", requests[1].full_url)
        self.assertIn(("Apikey", "secret-key"), requests[0].header_items())


if __name__ == "__main__":
    unittest.main()
