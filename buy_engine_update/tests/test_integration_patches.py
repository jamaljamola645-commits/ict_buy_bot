"""اختبارات الملفات الموجودة بعد التعديل (بدون قاعدة بيانات حقيقية): نستبدل psycopg2/requests/exchange_client بـstubs."""
import importlib
import sys
import types
import unittest
from unittest import mock

import tests.scenarios  # noqa: F401  (يضمن stub لـdotenv)


def _install_stubs():
    pg = types.ModuleType("psycopg2")
    pg.connect = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no db in tests"))
    ex = types.ModuleType("psycopg2.extras")
    ex.Json = lambda obj, dumps=None: ("JSON", obj)
    ex.RealDictCursor = object
    pg.extras = ex
    sys.modules["psycopg2"], sys.modules["psycopg2.extras"] = pg, ex
    ec = types.ModuleType("exchange_client")

    class ExchangeBackoffError(Exception):
        remaining_seconds = 1
    ec.ExchangeBackoffError = ExchangeBackoffError
    sys.modules["exchange_client"] = ec
    rq = types.ModuleType("requests")
    rq.post = rq.get = lambda *a, **k: None
    sys.modules.setdefault("requests", rq)


_install_stubs()
import trade_tracker as tt        # noqa: E402
import signal_log as sl           # noqa: E402
import state_store as ss          # noqa: E402
import telegram_notifier as tn    # noqa: E402


class FakeCur:
    def __init__(self):
        self.calls = []

    def execute(self, sql, params=None):
        self.calls.append((sql, params))


class TestTradeTracker(unittest.TestCase):
    def test_schema_has_new_columns_and_keeps_old_ones(self):
        for col in ("source", "strategy_name", "setup_type", "market_regime", "score", "risk_usdt",
                    "position_usdt", "signal_id", "closed_at"):
            self.assertIn(f"ADD COLUMN IF NOT EXISTS {col}", tt._SCHEMA_SQL)
        self.assertIn("ADD COLUMN IF NOT EXISTS filled", tt._SCHEMA_SQL)      # لم يُحذف شيء من القديم

    def _run_add(self, trade):
        cur = FakeCur()
        with mock.patch.object(tt, "_DATABASE_URL", "x"), mock.patch.object(tt, "ensure_trades_schema"), \
                mock.patch.object(tt, "_db", lambda fn: fn(cur)):
            ok = tt.add_trade(trade)
        return ok, cur.calls[0]

    def test_add_trade_smc_default_unchanged(self):
        ok, (sql, params) = self._run_add({"symbol": "A/USDT", "entry": 1, "sl": .9, "tp1": 1.1, "tp2": 1.2, "tp3": 1.3,
                                           "message_id": 5, "start_candle_ts": "t", "entry_is_limit": True})
        self.assertTrue(ok)
        self.assertEqual(sql.count("%s"), len(params))
        self.assertEqual(params[8], False)             # filled=False لإشارات Limit كما كان
        self.assertEqual(params[9], "SMC")             # source الافتراضي
        self.assertIsNone(params[10])

    def test_add_trade_buy_engine_fields(self):
        ok, (sql, params) = self._run_add({
            "symbol": "A/USDT", "entry": 1, "sl": .9, "tp1": 1.1, "tp2": 1.2, "tp3": None, "message_id": 5,
            "start_candle_ts": "t", "entry_is_limit": False, "source": "BUY_ENGINE", "strategy_name": "RS_BREAKOUT",
            "setup_type": "RS_BREAKOUT", "market_regime": "RANGE", "score": 80.0, "risk_usdt": 2.5,
            "position_usdt": 50.0, "signal_id": "sid"})
        self.assertEqual(sql.count("%s"), len(params))
        self.assertEqual((params[8], params[9], params[10], params[-1]), (True, "BUY_ENGINE", "RS_BREAKOUT", "sid"))

    def test_apply_sets_closed_at_only_on_close(self):
        cur = FakeCur()
        t = {"id": 1, "symbol": "A/USDT", "message_id": 3}
        with mock.patch.object(tt, "_DATABASE_URL", "x"), mock.patch.object(tt, "_db", lambda fn: fn(cur)):
            tt._apply(t, {"tp1_hit": True})
            tt._apply(t, {"status": "CLOSED", "closed_reason": "SL"})
        self.assertNotIn("closed_at", cur.calls[0][0])
        self.assertIn("closed_at = now()", cur.calls[1][0])

    def test_fetch_buy_trades_filters_by_source(self):
        cur = FakeCur()
        cur.fetchall = lambda: [{"id": 1}]
        with mock.patch.object(tt, "_DATABASE_URL", "x"), mock.patch.object(tt, "ensure_trades_schema"), \
                mock.patch.object(tt, "_db", lambda fn: fn(cur)):
            rows = tt.fetch_buy_trades(8)
            tt.fetch_buy_trades(None)
        self.assertEqual(rows, [{"id": 1}])
        self.assertTrue(all("source = 'BUY_ENGINE'" in c[0] for c in cur.calls))


class TestSignalLog(unittest.TestCase):
    def test_log_buy_event_inserts_and_never_raises(self):
        cur = FakeCur()

        class Conn:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def cursor(s): return types.SimpleNamespace(__enter__=lambda x: cur, __exit__=lambda *a: False)
            def close(s): pass

        class Ctx:
            def __enter__(s): return cur
            def __exit__(s, *a): return False

        conn = mock.MagicMock()
        conn.__enter__.return_value = conn
        conn.cursor.return_value = Ctx()
        with mock.patch.object(sl, "_DATABASE_URL", "x"), mock.patch.object(sl, "_get_connection", lambda: conn), \
                mock.patch.object(sl, "_buy_schema_ready", False):
            sl.log_buy_event({"signal_id": "s", "symbol": "A/USDT", "strategy_name": "X", "outcome": "SENT", "score": 80})
        inserts = [c for c in cur.calls if "INSERT INTO buy_signal_events" in c[0]]
        self.assertEqual(len(inserts), 1)
        self.assertEqual(inserts[0][0].count("%s"), len(inserts[0][1]))
        # فشل الاتصال لا يرفع استثناءً
        with mock.patch.object(sl, "_DATABASE_URL", "x"), mock.patch.object(sl, "_get_connection", side_effect=RuntimeError("x")):
            sl.log_buy_event({"symbol": "A/USDT", "strategy_name": "X", "outcome": "REJECTED"})
        # بدون DATABASE_URL: لا شيء
        with mock.patch.object(sl, "_DATABASE_URL", ""):
            sl.log_buy_event({"symbol": "A/USDT", "strategy_name": "X", "outcome": "REJECTED"})

    def test_smc_schema_sql_untouched(self):
        self.assertNotIn("buy_signal_events", sl._SIGNAL_EVENTS_SCHEMA_SQL + sl._SETUP_EVENTS_SCHEMA_SQL + sl._REGIME_LOG_SCHEMA_SQL)
        self.assertIn("buy_signal_events", sl._BUY_EVENTS_SCHEMA_SQL)


class TestStateStoreCompat(unittest.TestCase):
    def test_buy_engine_key_coexists_with_smc_keys(self):
        with mock.patch.object(ss.StateStore, "_load", lambda self: {"pending_setups": {}, "sent_signals": {"A/USDT": 1.0}}):
            st = ss.StateStore("x")
        from buy_strategy import BuyStateManager
        import config
        m = BuyStateManager(st, config.BuyConfig)
        m.mark_sent("sid", "A/USDT", "RS_BREAKOUT")
        self.assertEqual(st.data["sent_signals"], {"A/USDT": 1.0})
        self.assertIn("buy_engine", st.data)
        self.assertIn("buy_engine", st._dump())                       # قابل للتسلسل JSON
        self.assertFalse(st.is_in_cooldown("B/USDT"))                  # وظائف SMC كما هي


class TestTelegramFormat(unittest.TestCase):
    SIG = {"is_buy_engine": True, "symbol": "XYZ/USDT", "strategy_name": "CAPITULATION_REVERSAL",
           "display_name": "Capitulation Reversal", "market_regime": "RECOVERY", "timeframe": "15m", "entry": 1.0,
           "sl": 0.97, "tp1": 1.03, "tp2": 1.07, "stop_pct": 3.0, "rr_tp1": 1.0, "rr_tp2": 2.3, "score": 86, "grade": "A",
           "position_qty": 50.0, "position_usdt": 50.0, "risk_usdt": 1.5, "tp1_label": "fib_61.8%", "tp2_label": "drop_origin",
           "reasons": ["Selling pressure weakened."], "invalidation": "Below the low."}

    def test_buy_signal_format_and_routing(self):
        n = tn.TelegramNotifier("t", "1", "2")
        text = n._format_buy_signal(self.SIG)
        for must in ("SPOT BUY SIGNAL", "Capitulation Reversal", "Recovery", "Score: 86/100", "Signal Quality: A",
                     "Reason:", "Invalidation:", "not SMC", "estimates"):
            self.assertIn(must, text)
        sent = {}
        with mock.patch.object(tn.TelegramNotifier, "_send", lambda self, chat, t: sent.update(chat=chat, text=t) or 42):
            self.assertEqual(n.send_signal(self.SIG), 42)
        self.assertEqual(sent["chat"], "1")
        self.assertIn("SPOT BUY SIGNAL", sent["text"])

    def test_smc_formats_not_affected(self):
        n = tn.TelegramNotifier("t", "1", "2")
        self.assertTrue(hasattr(n, "_format_signal") and hasattr(n, "_format_reversal"))
        self.assertIsNone(n.buy_stats_fn)


if __name__ == "__main__":
    unittest.main()
