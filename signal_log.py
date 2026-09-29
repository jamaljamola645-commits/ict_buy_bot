"""
signal_log.py
=============
تسجيل كل نتيجة build_signal() + كل حدث في دورة حياة الـSetup + لقطات دورية
لحالة البوابة العامة (BTC Regime + Breadth) في قاعدة بيانات Postgres خارجية
(Neon) -- مستقلة عن دورة حياة قرص Render.

مبدأ أساسي: فشل التسجيل لا يجب أن يوقف البوت أو يمنع إرسال أي إشارة أبدًا --
كل عملية هنا محاطة بـtry/except وتُسجَّل كـwarning فقط عند الفشل.

تصحيح مهم: كل التسلسل إلى JSON يمر الآن عبر _safe_json() التي تُحوّل تلقائيًا
أي قيمة غير قابلة للتسلسل المباشر (numpy.float64/int64، pandas.Timestamp،
Decimal، إلخ) إلى نص بدل رمي استثناء يُبتلَع بصمت داخل try/except -- هذا بالضبط
ما كان يمنع تسجيل setup_events دون أي رسالة خطأ واضحة.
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
    """Json آمن لـpsycopg2: أي قيمة لا يعرفها json.dumps القياسي (numpy/Timestamp/
    Decimal...) تُحوَّل تلقائيًا إلى str() بدل رمي TypeError صامت."""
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
    raw_setup JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_setup_events_symbol ON setup_events (symbol);
CREATE INDEX IF NOT EXISTS idx_setup_events_event_type ON setup_events (event_type);
CREATE INDEX IF NOT EXISTS idx_setup_events_created_at ON setup_events (created_at);
"""

# جديد: لقطة دورية لحالة البوابة العامة -- تُجيب على "كم % من الوقت كانت
# scan_for_new_setups تعمل فعليًا؟" دون الحاجة لطلبات /regime يدوية متكررة.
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

_schema_ready = False


def _get_connection():
    if not _DATABASE_URL:
        return None
    return psycopg2.connect(_DATABASE_URL, connect_timeout=5)


def ensure_schema() -> None:
    """يُنشئ الجداول الثلاثة والفهارس إن لم تكن موجودة. آمن للاستدعاء عدة مرات.
    ملاحظة: CREATE TABLE IF NOT EXISTS لا يُعدّل جدولًا موجودًا مسبقًا أبدًا --
    أي تعديل لاحق على تعريف عمود يتطلب ALTER TABLE يدوي في Neon."""
    global _schema_ready
    if _schema_ready or not _DATABASE_URL:
        if not _DATABASE_URL:
            log.warning("⚠️ DATABASE_URL غير مضبوط -- تسجيل الإشارات/الـsetups/الريجيم معطّل.")
        return
    try:
        conn = _get_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute(_SIGNAL_EVENTS_SCHEMA_SQL)
                cur.execute(_SETUP_EVENTS_SCHEMA_SQL)
                cur.execute(_REGIME_LOG_SCHEMA_SQL)
        conn.close()
        _schema_ready = True
        log.info("✅ signal_events + setup_events + regime_log: تم التحقق منها في Neon.")
    except Exception as e:
        log.warning(f"⚠️ تعذّر تهيئة الجداول (سيُعاد المحاولة عند أول تسجيل): {e}")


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

        penetration_atr = (extra or {}).get("penetration_atr")
        displacement_body_atr = (extra or {}).get("displacement_body_atr")

        conn = _get_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO setup_events
                        (symbol, event_type, reason, zone_type, zone_low, zone_high,
                         entry_price, sl, swing_low, sweep_low, penetration_atr,
                         displacement_body_atr, candles_waited, raw_setup)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        symbol, event_type, reason, setup.zone_type, setup.zone_low, setup.zone_high,
                        setup.entry_price, setup.sl, setup.swing_low, setup.sweep_low,
                        penetration_atr, displacement_body_atr, setup.candles_waited, _safe_json(payload),
                    ),
                )
        conn.close()
    except Exception as e:
        log.warning(f"⚠️ فشل تسجيل حدث setup ({event_type}) لـ{symbol} في Neon: {e}")


def log_regime_snapshot(regime: dict, breadth: dict | None) -> None:
    """لقطة واحدة لحالة البوابة العامة. main.py يتحكم بمعدّل الاستدعاء."""
    if not _DATABASE_URL:
        return
    ensure_schema()

    from config import Config  # استيراد محلي لتفادي اعتمادية دائرية محتملة

    trend_ok = bool(regime.get("trend_ok"))
    vol_regime_ok = bool(regime.get("vol_regime_ok"))
    shock = bool(regime.get("shock"))
    breadth_pct = (breadth or {}).get("breadth_pct", 0.0)
    breadth_status = (breadth or {}).get("status")
    gate_open = trend_ok and vol_regime_ok and (not shock) and (breadth_pct >= Config.BREADTH_WEAK_MIN)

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
