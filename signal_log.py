"""
signal_log.py
=============
تسجيل كل نتيجة build_signal() (مقبولة أو مرفوضة) + كل حدث في دورة حياة
الـSetup (إنشاء/إلغاء/انتهاء/مراقبة ثانوية) في قاعدة بيانات Postgres خارجية
(Neon) -- مستقلة عن دورة حياة قرص Render، ولا تتأثر بإعادة النشر.

مبدأ أساسي: فشل التسجيل لا يجب أن يوقف البوت أو يمنع إرسال أي إشارة أبدًا --
كل عملية هنا محاطة بـtry/except وتُسجَّل كـwarning فقط عند الفشل، ثم يُكمل
البوت عمله بشكل طبيعي كما لو لم يحدث شيء.
"""

from __future__ import annotations
import logging
import os
from dataclasses import asdict

import psycopg2
from psycopg2.extras import Json

log = logging.getLogger("ICT-Buy-Bot.signal_log")

_DATABASE_URL = os.getenv("DATABASE_URL", "")

_SIGNAL_EVENTS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS signal_events (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    symbol TEXT NOT NULL,
    outcome TEXT NOT NULL,          -- 'ACCEPTED' | 'REJECTED'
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

# جديد: أحداث دورة حياة الـSetup قبل وصولها (أو دون وصولها) لمرحلة build_signal --
# تحديدًا NEW/CANCEL/EXPIRE/SECONDARY_WATCH_ENTER، وهي بالضبط ما كان غائبًا
# عند سؤال "هل الأوردر بلوك في مكانه الصحيح؟" لحالتي ONDO وMARSCOIN.
_SETUP_EVENTS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS setup_events (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    symbol TEXT NOT NULL,
    event_type TEXT NOT NULL,       -- 'NEW' | 'CANCEL' | 'EXPIRE' | 'SECONDARY_WATCH_ENTER'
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
    raw_setup JSONB NOT NULL        -- كامل PendingSetup + (عند NEW فقط) لقطات
                                     -- OHLC/idx الدقيقة لكل شمعة محورية
);
CREATE INDEX IF NOT EXISTS idx_setup_events_symbol ON setup_events (symbol);
CREATE INDEX IF NOT EXISTS idx_setup_events_event_type ON setup_events (event_type);
CREATE INDEX IF NOT EXISTS idx_setup_events_created_at ON setup_events (created_at);
"""

_schema_ready = False


def _get_connection():
    if not _DATABASE_URL:
        return None
    return psycopg2.connect(_DATABASE_URL, connect_timeout=5)


def ensure_schema() -> None:
    """يُنشئ جدولي signal_events وsetup_events والفهارس إن لم تكن موجودة. آمن للاستدعاء عدة مرات."""
    global _schema_ready
    if _schema_ready or not _DATABASE_URL:
        if not _DATABASE_URL:
            log.warning("⚠️ DATABASE_URL غير مضبوط -- تسجيل الإشارات/الـsetups معطّل (البوت سيعمل بشكل طبيعي).")
        return
    try:
        conn = _get_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute(_SIGNAL_EVENTS_SCHEMA_SQL)
                cur.execute(_SETUP_EVENTS_SCHEMA_SQL)
        conn.close()
        _schema_ready = True
        log.info("✅ signal_events + setup_events: تم التحقق من الجداول/الفهارس في Neon.")
    except Exception as e:
        log.warning(f"⚠️ تعذّر تهيئة الجداول (سيُعاد المحاولة عند أول تسجيل): {e}")


def log_signal_event(symbol: str, signal: dict) -> None:
    """signal: القاموس الكامل الناتج عن signal_engine.build_signal() كما هو تمامًا."""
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
                    (symbol, outcome, reason, score, rating, net_rr, ev, entry_zone_type, Json(signal)),
                )
        conn.close()
    except Exception as e:
        log.warning(f"⚠️ فشل تسجيل حدث الإشارة لـ{symbol} في Neon (تم تجاوزه دون إيقاف البوت): {e}")


def log_setup_event(symbol: str, event_type: str, setup, reason: str | None = None, extra: dict | None = None) -> None:
    """
    event_type: 'NEW' | 'CANCEL' | 'EXPIRE' | 'SECONDARY_WATCH_ENTER'
    setup: كائن PendingSetup (state_store.PendingSetup).
    extra: عند NEW فقط -- لقطات OHLC/idx دقيقة لشموع swing/sweep/displacement/
    zone_origin، تُمكّن التحقق لاحقًا من صحة اختيار المنطقة عبر SQL بدل صورة شارت.
    """
    if not _DATABASE_URL:
        return

    ensure_schema()

    payload = asdict(setup)
    # last_evaluated_candle_ts قد يكون pandas Timestamp -- غير قابل للتسلسل JSON
    # مباشرة، فنحوّله لنص أولًا كي لا يفشل التسجيل بصمت.
    if payload.get("last_evaluated_candle_ts") is not None:
        payload["last_evaluated_candle_ts"] = str(payload["last_evaluated_candle_ts"])
    if extra:
        payload["extra"] = extra

    penetration_atr = (extra or {}).get("penetration_atr")
    displacement_body_atr = (extra or {}).get("displacement_body_atr")

    try:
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
                        penetration_atr, displacement_body_atr, setup.candles_waited, Json(payload),
                    ),
                )
        conn.close()
    except Exception as e:
        log.warning(f"⚠️ فشل تسجيل حدث setup ({event_type}) لـ{symbol} في Neon (تم تجاوزه دون إيقاف البوت): {e}")
