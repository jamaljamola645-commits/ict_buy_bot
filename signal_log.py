"""
signal_log.py
=============
تسجيل كل نتيجة build_signal() + كل حدث في دورة حياة الـSetup + لقطات دورية
لحالة البوابة العامة (BTC Regime + Breadth) في قاعدة بيانات Postgres خارجية (Neon).
"""

from __future__ import annotations
import json
import logging
import os
import time
from dataclasses import asdict

import psycopg2
from psycopg2.extras import Json

log = logging.getLogger("ICT-Buy-Bot.signal_log")

_DATABASE_URL = os.getenv("DATABASE_URL", "")


def _safe_json(obj):
    return Json(obj, dumps=lambda o: json.dumps(o, default=str))


_SIGNAL_EVENTS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS signal_events (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    symbol TEXT NOT NULL,
    outcome TEXT NOT NULL,
    reason TEXT,
    score DOUBLE PRECISION,
    rating TEXT,
    net_rr DOUBLE PRECISION,
    ev DOUBLE PRECISION,
    entry_zone_type TEXT,
    raw_signal JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_signal_events_symbol ON signal_events (symbol);
CREATE INDEX IF NOT EXISTS idx_signal_events_outcome ON signal_events (outcome);
CREATE INDEX IF NOT EXISTS idx_signal_events_created_at ON signal_events (created_at);
"""

_SETUP_EVENTS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS setup_events (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    symbol TEXT NOT NULL,
    event_type TEXT NOT NULL,
    reason TEXT,
    zone_type TEXT,
    zone_low DOUBLE PRECISION,
    zone_high DOUBLE PRECISION,
    entry_price DOUBLE PRECISION,
    sl DOUBLE PRECISION,
    swing_low DOUBLE PRECISION,
    sweep_low DOUBLE PRECISION,
    penetration_atr DOUBLE PRECISION,
    displacement_body_atr DOUBLE PRECISION,
    candles_waited INTEGER,
    ob_candle_ts TEXT,
    ob_idx INTEGER,
    ob_open DOUBLE PRECISION,
    ob_high DOUBLE PRECISION,
    ob_low DOUBLE PRECISION,
    ob_close DOUBLE PRECISION,
    raw_setup JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_setup_events_symbol ON setup_events (symbol);
CREATE INDEX IF NOT EXISTS idx_setup_events_event_type ON setup_events (event_type);
CREATE INDEX IF NOT EXISTS idx_setup_events_created_at ON setup_events (created_at);
"""

# ترقية الجداول القديمة تلقائياً دون إتلاف البيانات
_SETUP_EVENTS_MIGRATION_SQL = """
ALTER TABLE setup_events ADD COLUMN IF NOT EXISTS ob_candle_ts TEXT;
ALTER TABLE setup_events ADD COLUMN IF NOT EXISTS ob_idx INTEGER;
ALTER TABLE setup_events ADD COLUMN IF NOT EXISTS ob_open DOUBLE PRECISION;
ALTER TABLE setup_events ADD COLUMN IF NOT EXISTS ob_high DOUBLE PRECISION;
ALTER TABLE setup_events ADD COLUMN IF NOT EXISTS ob_low DOUBLE PRECISION;
ALTER TABLE setup_events ADD COLUMN IF NOT EXISTS ob_close DOUBLE PRECISION;
"""

_REGIME_LOG_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS regime_log (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    trend_ok BOOLEAN NOT NULL,
    trend_fail_reasons TEXT,
    vol_regime_ok BOOLEAN NOT NULL,
    vol_percentile DOUBLE PRECISION,
    vol_fail_reason TEXT,
    shock BOOLEAN NOT NULL,
    shock_reasons TEXT,
    rsi DOUBLE PRECISION,
    btc_close DOUBLE PRECISION,
    breadth_pct DOUBLE PRECISION,
    breadth_status TEXT,
    gate_open BOOLEAN NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_regime_log_created_at ON regime_log (created_at);
CREATE INDEX IF NOT EXISTS idx_regime_log_gate_open ON regime_log (gate_open);
"""

_BUY_EVENTS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS buy_signal_events (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    source TEXT NOT NULL DEFAULT 'BUY_ENGINE',
    signal_id TEXT,
    symbol TEXT NOT NULL,
    strategy_name TEXT NOT NULL,
    setup_type TEXT,
    market_regime TEXT,
    outcome TEXT NOT NULL,
    reason TEXT,
    score DOUBLE PRECISION,
    grade TEXT,
    entry_price DOUBLE PRECISION,
    stop_loss DOUBLE PRECISION,
    take_profit_1 DOUBLE PRECISION,
    take_profit_2 DOUBLE PRECISION,
    rr DOUBLE PRECISION,
    raw JSONB
);
CREATE INDEX IF NOT EXISTS idx_buy_events_strategy ON buy_signal_events (strategy_name);
CREATE INDEX IF NOT EXISTS idx_buy_events_outcome ON buy_signal_events (outcome);
CREATE INDEX IF NOT EXISTS idx_buy_events_created_at ON buy_signal_events (created_at);
"""

_schema_ready = False
_buy_schema_ready = False


def _get_connection():
    if not _DATABASE_URL:
        return None
    return psycopg2.connect(_DATABASE_URL, connect_timeout=5)


def ensure_schema() -> None:
    global _schema_ready
    if _schema_ready or not _DATABASE_URL:
        if not _DATABASE_URL:
            log.warning("⚠️ DATABASE_URL غير مضبوط -- تسجيل الإشارات معطّل.")
        return
    try:
        conn = _get_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute(_SIGNAL_EVENTS_SCHEMA_SQL)
                cur.execute(_SETUP_EVENTS_SCHEMA_SQL)
                cur.execute(_SETUP_EVENTS_MIGRATION_SQL)  # تطبيق الترقية التلقائية للأعمدة الجديدة
                cur.execute(_REGIME_LOG_SCHEMA_SQL)
        conn.close()
        _schema_ready = True
        log.info("✅ signal_events + setup_events + regime_log: تم التحقق منها وتحديث الأعمدة في Neon.")
    except Exception as e:
        log.warning(f"⚠️ تعذّر تهيئة الجداول: {e}")


def log_signal_event(symbol: str, signal: dict) -> None:
    if not _DATABASE_URL:
        return
    ensure_schema()

    outcome = "REJECTED" if signal.get("rejected") else "ACCEPTED"
    reason = signal.get("reason") if signal.get("rejected") else None
    score = signal.get("score")
    if isinstance(score, dict):
        score = score.get("total")
    rating = signal.get("rating")
    net_rr = signal.get("net_rr")
    ev = signal.get("ev")
    entry_zone_type = signal.get("entry_zone_type")

    try:
        conn = _get_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO signal_events
                        (symbol, outcome, reason, score, rating, net_rr, ev, entry_zone_type, raw_signal)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (symbol, outcome, reason, score, rating, net_rr, ev, entry_zone_type, _safe_json(signal)),
                )
        conn.close()
    except Exception as e:
        log.warning(f"⚠️ فشل تسجيل حدث الإشارة لـ{symbol} في Neon: {e}")


def log_setup_event(symbol: str, event_type: str, setup, reason: str | None = None, extra: dict | None = None) -> None:
    if not _DATABASE_URL:
        return
    ensure_schema()

    try:
        payload = asdict(setup)
        if payload.get("last_evaluated_candle_ts") is not None:
            payload["last_evaluated_candle_ts"] = str(payload["last_evaluated_candle_ts"])
        if extra:
            payload["extra"] = extra

        extra_dict = extra or {}
        penetration_atr = extra_dict.get("penetration_atr")
        displacement_body_atr = extra_dict.get("displacement_body_atr")

        # استخراج تفاصيل شمعة الـ OB إن وجدت
        ob_candle = extra_dict.get("zone_origin_candle") or extra_dict.get("ob_candle") or {}
        ob_candle_ts = ob_candle.get("timestamp")
        ob_idx = ob_candle.get("idx")
        ob_open = ob_candle.get("open")
        ob_high = ob_candle.get("high")
        ob_low = ob_candle.get("low")
        ob_close = ob_candle.get("close")

        conn = _get_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO setup_events
                        (symbol, event_type, reason, zone_type, zone_low, zone_high,
                         entry_price, sl, swing_low, sweep_low, penetration_atr,
                         displacement_body_atr, candles_waited,
                         ob_candle_ts, ob_idx, ob_open, ob_high, ob_low, ob_close,
                         raw_setup)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        symbol, event_type, reason, setup.zone_type, setup.zone_low, setup.zone_high,
                        setup.entry_price, setup.sl, setup.swing_low, setup.sweep_low,
                        penetration_atr, displacement_body_atr, setup.candles_waited,
                        ob_candle_ts, ob_idx, ob_open, ob_high, ob_low, ob_close,
                        _safe_json(payload),
                    ),
                )
        conn.close()
    except Exception as e:
        log.warning(f"⚠️ فشل تسجيل حدث setup ({event_type}) لـ{symbol} في Neon: {e}")


def log_regime_snapshot(regime: dict, breadth: dict | None) -> None:
    if not _DATABASE_URL:
        return
    ensure_schema()

    from config import Config

    trend_ok = bool(regime.get("trend_ok"))
    vol_regime_ok = bool(regime.get("vol_regime_ok"))
    shock = bool(regime.get("shock"))
    breadth_pct = (breadth or {}).get("breadth_pct", 0.0)
    breadth_status = (breadth or {}).get("status")
    gate_open = (
        (trend_ok or bool(regime.get("recovery_mode")))
        and vol_regime_ok and (not shock) and (breadth_pct >= Config.BREADTH_WEAK_MIN)
    )

    try:
        conn = _get_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO regime_log
                        (trend_ok, trend_fail_reasons, vol_regime_ok, vol_percentile, vol_fail_reason,
                         shock, shock_reasons, rsi, btc_close, breadth_pct, breadth_status, gate_open)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        trend_ok, ", ".join(regime.get("trend_fail_reasons") or []) or None,
                        vol_regime_ok, regime.get("vol_percentile"), regime.get("vol_fail_reason"),
                        shock, ", ".join(regime.get("shock_reasons") or []) or None,
                        regime.get("rsi"), regime.get("close"),
                        breadth_pct, breadth_status, gate_open,
                    ),
                )
        conn.close()
    except Exception as e:
        log.warning(f"⚠️ فشل تسجيل لقطة regime في Neon: {e}")

_breadth_min_cache: tuple = (0.0, None)


def get_breadth_min_since(hours: float = 24.0, max_age_seconds: float = 300.0) -> float | None:
    """أدنى breadth_pct مسجّل في regime_log خلال آخر N ساعة (None عند التعذّر). مُخزَّن 5 دقائق لتخفيف الاتصالات."""
    global _breadth_min_cache
    if not _DATABASE_URL:
        return None
    now = time.time()
    if now - _breadth_min_cache[0] < max_age_seconds:
        return _breadth_min_cache[1]
    ensure_schema()
    value = None
    try:
        conn = _get_connection()
        try:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT MIN(breadth_pct) FROM regime_log "
                        "WHERE created_at > now() - (%s * interval '1 hour')",
                        (float(hours),),
                    )
                    row = cur.fetchone()
        finally:
            conn.close()
        value = float(row[0]) if row and row[0] is not None else None
    except Exception as e:
        log.warning(f"⚠️ فشل قراءة أدنى breadth من regime_log: {e}")
    _breadth_min_cache = (now, value)
    return value


# ======================================================================
# محرك Spot Buy الجديد: سجل مستقل عن signal_events/setup_events الخاصة بـSMC
# ======================================================================
def ensure_buy_schema() -> None:
    global _buy_schema_ready
    if _buy_schema_ready or not _DATABASE_URL:
        return
    try:
        conn = _get_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute(_BUY_EVENTS_SCHEMA_SQL)
        conn.close()
        _buy_schema_ready = True
    except Exception as e:
        log.warning(f"⚠️ تعذّرت تهيئة جدول buy_signal_events: {e}")


def log_buy_event(ev: dict) -> None:
    """
    يسجّل قبول/رفض/إلغاء إشارة المحرك الجديد (outcome = SENT | REJECTED | CANCELLED) مع السبب.
    المفاتيح المقروءة: signal_id, symbol, strategy_name, setup_type, market_regime, outcome, reason,
    score, grade, entry, sl, tp1, tp2, rr, raw. لا يرفع استثناءً أبدًا (التسجيل لا يوقف المحرك).
    """
    if not _DATABASE_URL:
        return
    ensure_buy_schema()
    try:
        conn = _get_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO buy_signal_events
                        (signal_id, symbol, strategy_name, setup_type, market_regime, outcome, reason,
                         score, grade, entry_price, stop_loss, take_profit_1, take_profit_2, rr, raw)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        ev.get("signal_id"), ev["symbol"], ev["strategy_name"], ev.get("setup_type"),
                        ev.get("market_regime"), ev["outcome"], ev.get("reason"), ev.get("score"), ev.get("grade"),
                        ev.get("entry"), ev.get("sl"), ev.get("tp1"), ev.get("tp2"), ev.get("rr"),
                        _safe_json(ev.get("raw") or {}),
                    ),
                )
        conn.close()
    except Exception as e:
        log.warning(f"⚠️ فشل تسجيل حدث المحرك الجديد لـ{ev.get('symbol')} في Neon: {e}")
