"""
signal_log.py
=============
تسجيل كل نتيجة build_signal() (مقبولة أو مرفوضة) في قاعدة بيانات Postgres
خارجية (Neon) -- مستقلة عن دورة حياة قرص Render، ولا تتأثر بإعادة النشر.

مبدأ أساسي: فشل التسجيل لا يجب أن يوقف البوت أو يمنع إرسال أي إشارة أبدًا --
كل عملية هنا محاطة بـtry/except وتُسجَّل كـwarning فقط عند الفشل، ثم يُكمل
البوت عمله بشكل طبيعي كما لو لم يحدث شيء.
"""

from __future__ import annotations
import logging
import os

import psycopg2
from psycopg2.extras import Json

log = logging.getLogger("ICT-Buy-Bot.signal_log")

_DATABASE_URL = os.getenv("DATABASE_URL", "")

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS signal_events (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    symbol TEXT NOT NULL,
    outcome TEXT NOT NULL,          -- 'ACCEPTED' | 'REJECTED'
    reason TEXT,                    -- سبب الرفض إن وُجد (NULL عند القبول)
    score DOUBLE PRECISION,
    rating TEXT,
    net_rr DOUBLE PRECISION,
    ev DOUBLE PRECISION,
    entry_zone_type TEXT,
    raw_signal JSONB NOT NULL       -- القاموس الكامل من build_signal() كما هو، بلا فقدان أي حقل
);
CREATE INDEX IF NOT EXISTS idx_signal_events_symbol ON signal_events (symbol);
CREATE INDEX IF NOT EXISTS idx_signal_events_outcome ON signal_events (outcome);
CREATE INDEX IF NOT EXISTS idx_signal_events_created_at ON signal_events (created_at);
"""

_schema_ready = False


def _get_connection():
    if not _DATABASE_URL:
        return None
    return psycopg2.connect(_DATABASE_URL, connect_timeout=5)


def ensure_schema() -> None:
    """يُنشئ الجدول والفهارس إن لم تكن موجودة. آمن للاستدعاء عدة مرات."""
    global _schema_ready
    if _schema_ready or not _DATABASE_URL:
        if not _DATABASE_URL:
            log.warning("⚠️ DATABASE_URL غير مضبوط -- تسجيل الإشارات معطّل (البوت سيعمل بشكل طبيعي).")
        return
    try:
        conn = _get_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute(_SCHEMA_SQL)
        conn.close()
        _schema_ready = True
        log.info("✅ signal_events: تم التحقق من الجدول/الفهارس في Neon.")
    except Exception as e:
        log.warning(f"⚠️ تعذّر تهيئة جدول signal_events (سيُعاد المحاولة عند أول تسجيل): {e}")


def log_signal_event(symbol: str, signal: dict) -> None:
    """
    signal: القاموس الكامل الناتج عن signal_engine.build_signal() كما هو تمامًا
    (سواء rejected=True أو False) -- يُحفَظ خام بالكامل في raw_signal، بالإضافة
    إلى أعمدة مفهرسة شائعة الاستخدام في التحليل لاحقًا (لا حاجة لتعديل الجدول
    مستقبلًا عند إضافة حقول تشخيصية جديدة للـsignal نفسه -- ستُحفَظ تلقائيًا
    ضمن raw_signal).
    """
    if not _DATABASE_URL:
        return

    ensure_schema()

    outcome = "REJECTED" if signal.get("rejected") else "ACCEPTED"
    reason = signal.get("reason") if signal.get("rejected") else None
    score = signal.get("score")
    if isinstance(score, dict):  # بعض مسارات الرفض تُرجع score كـdict كامل من compute_quality_score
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
