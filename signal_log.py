"""
signal_log.py
=============
تسجيل كل نتيجة build_signal() + كل حدث في دورة حياة الـSetup + لقطات دورية
لحالة البوابة العامة (BTC Regime + Breadth) في قاعدة بيانات Postgres خارجية (Neon).

تعديل توفير الـCompute (الواجهة العامة والجداول دون أي تغيير):
  - الأحداث لم تعد تُكتب فورًا؛ تُخزَّن في الذاكرة مع وقتها الحقيقي (created_at) وتُكتب دفعة واحدة
    باتصال واحد عند بداية كل نافذة زمنية (افتراضيًا 30 دقيقة) وعند إيقاف البوت.
  - get_breadth_min_since() لم تعد تستعلم Neon كل دورة: تُحسب من سجل في الذاكرة
    (يُملأ مرة واحدة من regime_log عند التشغيل ثم يُحدَّث مع كل لقطة).
"""

from __future__ import annotations
import json
import logging
import math
import os
import threading
import time
from collections import deque
from dataclasses import asdict
from datetime import datetime, timezone

import psycopg2
from psycopg2.extras import execute_values

import neon_utils as _nu

log = logging.getLogger("ICT-Buy-Bot.signal_log")

_DATABASE_URL = os.getenv("DATABASE_URL", "")


# ----------------------------------------------------------------------
# أدوات مساعدة
# ----------------------------------------------------------------------
def _clean_nan(o):
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: _clean_nan(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean_nan(v) for v in o]
    return o


def _json_text(obj) -> str:
    """نص JSON صالح لـjsonb (يُسلسَل وقت التسجيل لا وقت التفريغ، وتُحوَّل NaN/Inf إلى null)."""
    try:
        return json.dumps(obj, default=str, allow_nan=False)
    except ValueError:
        return json.dumps(_clean_nan(obj), default=str, allow_nan=False)


def _f(x):
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def _now():
    return datetime.now(timezone.utc)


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


def _get_connection(tag: str = "signal_log"):
    if not _DATABASE_URL:
        return None
    _nu.count_connection(tag)
    return psycopg2.connect(_DATABASE_URL, connect_timeout=5)


def ensure_schema() -> None:
    global _schema_ready
    if _schema_ready or not _DATABASE_URL:
        if not _DATABASE_URL:
            log.warning("⚠️ DATABASE_URL غير مضبوط -- تسجيل الإشارات معطّل.")
        return
    try:
        conn = _get_connection("signal_log.schema")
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


def ensure_buy_schema() -> None:
    global _buy_schema_ready
    if _buy_schema_ready or not _DATABASE_URL:
        return
    try:
        conn = _get_connection("signal_log.schema")
        with conn:
            with conn.cursor() as cur:
                cur.execute(_BUY_EVENTS_SCHEMA_SQL)
        conn.close()
        _buy_schema_ready = True
    except Exception as e:
        log.warning(f"⚠️ تعذّرت تهيئة جدول buy_signal_events: {e}")


# ======================================================================
# المخزن المؤقت (Write-behind) + التفريغ الدفعي
# ======================================================================
_lock = threading.RLock()
_buf_signal: list = []
_buf_setup: list = []
_buf_regime: list = []
_buf_buy: list = []

_FORCE_FLUSH_ROWS = 2000     # ضمانة ضد تضخّم الذاكرة: تفريغ فوري إن تجاوز أي مخزن هذا العدد
_MAX_BUFFER_ROWS = 20000     # سقف صلب (يُسقط الأقدم) في حال تعذّر الاتصال طويلًا
_last_flush_slot = _nu.current_slot()

_SIGNAL_INSERT = (
    "INSERT INTO signal_events (created_at, symbol, outcome, reason, score, rating, net_rr, ev, "
    "entry_zone_type, raw_signal) VALUES %s"
)
_SIGNAL_TPL = "(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)"

_SETUP_INSERT = (
    "INSERT INTO setup_events (created_at, symbol, event_type, reason, zone_type, zone_low, zone_high, "
    "entry_price, sl, swing_low, sweep_low, penetration_atr, displacement_body_atr, candles_waited, "
    "ob_candle_ts, ob_idx, ob_open, ob_high, ob_low, ob_close, raw_setup) VALUES %s"
)
_SETUP_TPL = "(" + ",".join(["%s"] * 20) + ",%s::jsonb)"

_REGIME_INSERT = (
    "INSERT INTO regime_log (created_at, trend_ok, trend_fail_reasons, vol_regime_ok, vol_percentile, "
    "vol_fail_reason, shock, shock_reasons, rsi, btc_close, breadth_pct, breadth_status, gate_open) VALUES %s"
)
_REGIME_TPL = "(" + ",".join(["%s"] * 13) + ")"

_BUY_INSERT = (
    "INSERT INTO buy_signal_events (created_at, signal_id, symbol, strategy_name, setup_type, market_regime, "
    "outcome, reason, score, grade, entry_price, stop_loss, take_profit_1, take_profit_2, rr, raw) VALUES %s"
)
_BUY_TPL = "(" + ",".join(["%s"] * 15) + ",%s::jsonb)"


def _push(buf: list, row: tuple) -> None:
    with _lock:
        buf.append(row)
        if len(buf) > _MAX_BUFFER_ROWS:
            del buf[: len(buf) - _MAX_BUFFER_ROWS]
        big = len(buf) >= _FORCE_FLUSH_ROWS
    if big:
        flush_all()
    else:
        _maybe_flush()


def _maybe_flush() -> None:
    if _nu.current_slot() != _last_flush_slot:
        flush_all()


def _flush_rows(conn, buf: list, insert_sql: str, template: str, label: str) -> bool:
    """يُدرج محتوى المخزن دفعة واحدة. يُرجع False إن انقطع الاتصال (تبقى الصفوف للمحاولة القادمة)."""
    if not buf:
        return True
    rows = list(buf)
    try:
        with conn:
            with conn.cursor() as cur:
                execute_values(cur, insert_sql, rows, template=template, page_size=500)
        del buf[: len(rows)]
        return True
    except (psycopg2.OperationalError, psycopg2.InterfaceError) as e:
        log.warning(f"⚠️ انقطع الاتصال أثناء كتابة {label} -- ستُعاد المحاولة في النافذة القادمة: {e}")
        return False
    except Exception as e:
        log.warning(f"⚠️ فشلت دفعة {label} ({len(rows)} صف): {e} -- إعادة المحاولة صفًا صفًا.")

    done = 0
    for r in rows:
        try:
            with conn:
                with conn.cursor() as cur:
                    execute_values(cur, insert_sql, [r], template=template)
        except (psycopg2.OperationalError, psycopg2.InterfaceError) as e:
            log.warning(f"⚠️ انقطع الاتصال أثناء كتابة {label}: {e}")
            del buf[:done]
            return False
        except Exception as e:
            log.warning(f"⚠️ أُسقط صف {label} غير صالح: {e}")
        done += 1
    del buf[:done]
    return True


def flush_all() -> None:
    """يكتب كل ما في المخازن المؤقتة إلى Neon باتصال واحد. آمن للاستدعاء في أي وقت."""
    global _last_flush_slot
    with _lock:
        _last_flush_slot = _nu.current_slot()   # أولًا: كي لا نعيد المحاولة كل استدعاء عند الفشل
        if not (_buf_signal or _buf_setup or _buf_regime or _buf_buy):
            return
        if not _DATABASE_URL:
            for b in (_buf_signal, _buf_setup, _buf_regime, _buf_buy):
                b.clear()
            return
        if not _schema_ready:
            ensure_schema()
        if _buf_buy and not _buy_schema_ready:
            ensure_buy_schema()
        try:
            conn = _get_connection("signal_log.flush")
        except Exception as e:
            log.warning(f"⚠️ تعذّر الاتصال بـNeon لتفريغ السجلات (ستبقى في الذاكرة): {e}")
            return
        try:
            _flush_rows(conn, _buf_signal, _SIGNAL_INSERT, _SIGNAL_TPL, "signal_events")
            _flush_rows(conn, _buf_setup, _SETUP_INSERT, _SETUP_TPL, "setup_events")
            _flush_rows(conn, _buf_regime, _REGIME_INSERT, _REGIME_TPL, "regime_log")
            if _buy_schema_ready:
                _flush_rows(conn, _buf_buy, _BUY_INSERT, _BUY_TPL, "buy_signal_events")
        finally:
            try:
                conn.close()
            except Exception:
                pass


_nu.register_flush(flush_all)


# ======================================================================
# واجهة التسجيل (نفس الأسماء والتواقيع السابقة)
# ======================================================================
def log_signal_event(symbol: str, signal: dict) -> None:
    if not _DATABASE_URL:
        return

    try:
        outcome = "REJECTED" if signal.get("rejected") else "ACCEPTED"
        reason = signal.get("reason") if signal.get("rejected") else None
        score = signal.get("score")
        if isinstance(score, dict):
            score = score.get("total")
        row = (
            _now(), symbol, outcome, reason, score, signal.get("rating"),
            signal.get("net_rr"), signal.get("ev"), signal.get("entry_zone_type"),
            _json_text(signal),
        )
    except Exception as e:
        log.warning(f"⚠️ فشل تجهيز حدث الإشارة لـ{symbol}: {e}")
        return
    _push(_buf_signal, row)


def log_setup_event(symbol: str, event_type: str, setup, reason: str | None = None, extra: dict | None = None) -> None:
    if not _DATABASE_URL:
        return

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
        row = (
            _now(), symbol, event_type, reason, setup.zone_type, setup.zone_low, setup.zone_high,
            setup.entry_price, setup.sl, setup.swing_low, setup.sweep_low,
            penetration_atr, displacement_body_atr, setup.candles_waited,
            ob_candle.get("timestamp"), ob_candle.get("idx"), ob_candle.get("open"),
            ob_candle.get("high"), ob_candle.get("low"), ob_candle.get("close"),
            _json_text(payload),
        )
    except Exception as e:
        log.warning(f"⚠️ فشل تجهيز حدث setup ({event_type}) لـ{symbol}: {e}")
        return
    _push(_buf_setup, row)


# ---- سجل breadth في الذاكرة (بديل استعلام MIN من regime_log كل دورة) ----
_breadth_hist: deque = deque()          # (epoch_seconds, breadth_pct)
_BREADTH_KEEP_SECONDS = 7 * 24 * 3600
_breadth_seeded = False
_breadth_seed_retry_at = 0.0


def _breadth_append(ts: float, pct: float) -> None:
    with _lock:
        _breadth_hist.append((ts, pct))
        cutoff = ts - _BREADTH_KEEP_SECONDS
        while _breadth_hist and _breadth_hist[0][0] < cutoff:
            _breadth_hist.popleft()


def _seed_breadth_history() -> None:
    """مرة واحدة عند التشغيل: يملأ السجل من regime_log كي لا نفقد ذاكرة آخر أيام الـbreadth بعد إعادة التشغيل."""
    global _breadth_seeded, _breadth_seed_retry_at
    if _breadth_seeded or time.time() < _breadth_seed_retry_at:
        return
    ensure_schema()
    try:
        conn = _get_connection("signal_log.breadth_seed")
        try:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT EXTRACT(EPOCH FROM created_at), breadth_pct FROM regime_log "
                        "WHERE created_at > now() - (%s * interval '1 second') AND breadth_pct IS NOT NULL "
                        "ORDER BY created_at",
                        (float(_BREADTH_KEEP_SECONDS),),
                    )
                    rows = cur.fetchall()
        finally:
            conn.close()
        with _lock:
            existing = list(_breadth_hist)
            _breadth_hist.clear()
            for ts, pct in rows:
                _breadth_hist.append((float(ts), float(pct)))
            for item in existing:
                _breadth_hist.append(item)
        _breadth_seeded = True
    except Exception as e:
        log.warning(f"⚠️ فشل تحميل سجل breadth من regime_log: {e}")
        _breadth_seed_retry_at = time.time() + 300


def log_regime_snapshot(regime: dict, breadth: dict | None) -> None:
    if not _DATABASE_URL:
        return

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

    now_dt = _now()
    try:
        _breadth_append(now_dt.timestamp(), float(breadth_pct))
    except (TypeError, ValueError):
        pass

    row = (
        now_dt, trend_ok, ", ".join(regime.get("trend_fail_reasons") or []) or None,
        vol_regime_ok, _f(regime.get("vol_percentile")), regime.get("vol_fail_reason"),
        shock, ", ".join(regime.get("shock_reasons") or []) or None,
        _f(regime.get("rsi")), _f(regime.get("close")),
        _f(breadth_pct), breadth_status, bool(gate_open),
    )
    _push(_buf_regime, row)


def get_breadth_min_since(hours: float = 24.0, max_age_seconds: float = 300.0) -> float | None:
    """أدنى breadth_pct مسجّل خلال آخر N ساعة (None عند عدم وجود بيانات). يُحسب من الذاكرة بلا اتصال بـNeon."""
    if not _DATABASE_URL:
        return None
    if not _breadth_seeded:
        _seed_breadth_history()
    cutoff = time.time() - float(hours) * 3600.0
    with _lock:
        vals = [pct for ts, pct in _breadth_hist if ts >= cutoff]
    return min(vals) if vals else None


# ======================================================================
# محرك Spot Buy الجديد: سجل مستقل عن signal_events/setup_events الخاصة بـSMC
# ======================================================================
def log_buy_event(ev: dict) -> None:
    """
    يسجّل قبول/رفض/إلغاء إشارة المحرك الجديد (outcome = SENT | REJECTED | CANCELLED) مع السبب.
    المفاتيح المقروءة: signal_id, symbol, strategy_name, setup_type, market_regime, outcome, reason,
    score, grade, entry, sl, tp1, tp2, rr, raw. لا يرفع استثناءً أبدًا (التسجيل لا يوقف المحرك).
    """
    if not _DATABASE_URL:
        return
    try:
        row = (
            _now(), ev.get("signal_id"), ev["symbol"], ev["strategy_name"], ev.get("setup_type"),
            ev.get("market_regime"), ev["outcome"], ev.get("reason"), ev.get("score"), ev.get("grade"),
            ev.get("entry"), ev.get("sl"), ev.get("tp1"), ev.get("tp2"), ev.get("rr"),
            _json_text(ev.get("raw") or {}),
        )
    except Exception as e:
        log.warning(f"⚠️ فشل تجهيز حدث المحرك الجديد لـ{ev.get('symbol') if isinstance(ev, dict) else '?'}: {e}")
        return
    _push(_buf_buy, row)
