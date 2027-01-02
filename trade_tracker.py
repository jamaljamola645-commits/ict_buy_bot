"""
trade_tracker.py
================
تتبع الصفقات النشطة بعد إرسال الإشارة: تنبيهات TP1/TP2/TP3 والوقف كردود (Reply)
على رسالة التوصية في Telegram. كل الحالة تُحفظ في Neon (بلا نسخة في الذاكرة):

  - active_trades : الصفقات وحالة أهدافها. تستمر المتابعة حتى يتحقق آخر هدف أو
                    يُضرب الوقف (أو يُغلق عند Breakeven بعد TP1).
  - trade_alerts  : صندوق صادر (Outbox). كل حدث يُسجَّل PENDING في نفس معاملة
                    تحديث الصفقة (ذرّيًا)، ثم يُرسَل؛ وإن فشل الإرسال يُعاد في
                    الدورات التالية حتى ينجح (حد أقصى _MAX_ALERT_ATTEMPTS محاولة).

تعديل توفير الـCompute (المنطق والواجهة دون تغيير):
  - لا اتصال بـNeon في الدورات الهادئة: الصفقات المفتوحة تُحفظ في ذاكرة العملية وتُحدَّث منها عند كل
    كتابة، ولا تُعاد قراءتها من Neon إلا مرة كل نافذة زمنية (30 دقيقة) أو بعد إضافة صفقة جديدة.
  - علامة "توجد تنبيهات معلّقة؟" في الذاكرة: لا SELECT على trade_alerts إلا عند وجود تنبيه فعلي.
  - تقدّم last_candle_ts بلا أي حدث يُحفظ في الذاكرة ويُكتب لـNeon مرة كل نافذة (أو عند الإيقاف).
    الأحداث (TP/SL/FILL...) تُكتب فورًا كما كان، ولا يتغيّر ما يُعاد معالجته بعد إعادة التشغيل
    لأن الشموع بلا أحداث تعطي نفس النتيجة عند إعادة تقييمها.
  - fetch_buy_trades مخزَّنة مؤقتًا وتُبطَل عند أي كتابة (صفقة جديدة/تحديث).
"""

from __future__ import annotations
import logging
import os
import threading

import pandas as pd
import psycopg2
from psycopg2.extras import RealDictCursor

from config import Config
from exchange_client import ExchangeBackoffError
import neon_utils as _nu

log = logging.getLogger("ICT-Buy-Bot.trade_tracker")
_DATABASE_URL = os.getenv("DATABASE_URL", "")

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS active_trades (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    symbol TEXT NOT NULL,
    entry DOUBLE PRECISION NOT NULL,
    sl DOUBLE PRECISION NOT NULL,
    tp1 DOUBLE PRECISION NOT NULL,
    tp2 DOUBLE PRECISION NOT NULL,
    tp3 DOUBLE PRECISION,
    message_id BIGINT,
    start_candle_ts TEXT NOT NULL,
    last_candle_ts TEXT,
    tp1_hit BOOLEAN NOT NULL DEFAULT FALSE,
    tp2_hit BOOLEAN NOT NULL DEFAULT FALSE,
    tp3_hit BOOLEAN NOT NULL DEFAULT FALSE,
    status TEXT NOT NULL DEFAULT 'OPEN',
    closed_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_active_trades_status ON active_trades (status);

CREATE TABLE IF NOT EXISTS trade_alerts (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    trade_id BIGINT NOT NULL,
    symbol TEXT NOT NULL,
    kind TEXT NOT NULL,
    level TEXT,
    price DOUBLE PRECISION NOT NULL,
    note TEXT,
    breakeven BOOLEAN NOT NULL DEFAULT FALSE,
    reply_to BIGINT,
    status TEXT NOT NULL DEFAULT 'PENDING',
    attempts INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_trade_alerts_status ON trade_alerts (status);
ALTER TABLE active_trades ADD COLUMN IF NOT EXISTS filled BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE active_trades ADD COLUMN IF NOT EXISTS fill_ts TEXT;
-- محرك Spot Buy الجديد: حقول تمييز المصدر والاستراتيجية (الصفوف القديمة تبقى source='SMC')
ALTER TABLE active_trades ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'SMC';
ALTER TABLE active_trades ADD COLUMN IF NOT EXISTS strategy_name TEXT;
ALTER TABLE active_trades ADD COLUMN IF NOT EXISTS setup_type TEXT;
ALTER TABLE active_trades ADD COLUMN IF NOT EXISTS market_regime TEXT;
ALTER TABLE active_trades ADD COLUMN IF NOT EXISTS score DOUBLE PRECISION;
ALTER TABLE active_trades ADD COLUMN IF NOT EXISTS risk_usdt DOUBLE PRECISION;
ALTER TABLE active_trades ADD COLUMN IF NOT EXISTS position_usdt DOUBLE PRECISION;
ALTER TABLE active_trades ADD COLUMN IF NOT EXISTS signal_id TEXT;
ALTER TABLE active_trades ADD COLUMN IF NOT EXISTS closed_at TIMESTAMPTZ;
-- أدنى سعر بعد التفعيل (صفقات REVERSAL) لضبط الوقف من النتائج
ALTER TABLE active_trades ADD COLUMN IF NOT EXISTS min_low DOUBLE PRECISION;
CREATE INDEX IF NOT EXISTS idx_active_trades_source ON active_trades (source);

-- نتيجة الصفقة للباكتست: OPEN (جارية/لم تُحسم) | SUCCESS (بلغت TP1 قبل الوقف) | LOSS (ضُرب الوقف قبل TP1)
-- | NOT_ENTERED (إشارة Limit لم تُملأ: فاتت الفرصة MISSED أو انتهت صلاحيتها -- ليست صفقة فعلية).
-- القرار لا يتغيّر بعد حسمه: صفقة بلغت TP1 ثم ضُرب وقفها لاحقًا تبقى SUCCESS.
ALTER TABLE active_trades ADD COLUMN IF NOT EXISTS result TEXT NOT NULL DEFAULT 'OPEN';
ALTER TABLE active_trades ADD COLUMN IF NOT EXISTS result_ts TEXT;
CREATE INDEX IF NOT EXISTS idx_active_trades_result ON active_trades (result);
-- ترحيل الصفوف القديمة (آمن للتكرار: يمسّ فقط الصفوف التي ما زالت OPEN)
UPDATE active_trades SET result = 'SUCCESS' WHERE result = 'OPEN' AND tp1_hit;
UPDATE active_trades SET result = 'LOSS' WHERE result = 'OPEN' AND status = 'CLOSED' AND closed_reason = 'SL';
UPDATE active_trades SET result = 'NOT_ENTERED'
    WHERE result = 'OPEN' AND closed_reason IN ('MISSED', 'UNFILLED_EXPIRED');

-- نسبة الإصابة لكل استراتيجية (تُحسب من نتائج الصفقات المحفوظة، فتبقى محدَّثة دائماً)
CREATE OR REPLACE VIEW strategy_stats AS
SELECT strategy,
       COUNT(*) FILTER (WHERE result IN ('SUCCESS', 'LOSS')) AS closed,
       COUNT(*) FILTER (WHERE result = 'SUCCESS') AS wins,
       COUNT(*) FILTER (WHERE result = 'LOSS') AS losses,
       ROUND(100.0 * COUNT(*) FILTER (WHERE result = 'SUCCESS')
             / NULLIF(COUNT(*) FILTER (WHERE result IN ('SUCCESS', 'LOSS')), 0), 1) AS win_rate
FROM (SELECT result,
             CASE WHEN source = 'BUY_ENGINE' THEN 'Spot: ' || COALESCE(strategy_name, '?')
                  WHEN setup_type = 'REVERSAL_CONFIRM' THEN 'REVERSAL (بتأكيد)'
                  WHEN setup_type = 'REVERSAL_RETEST' THEN 'REVERSAL (إعادة اختبار 1H)'
                  ELSE source END AS strategy
      FROM active_trades) t
GROUP BY strategy;
"""

_schema_ready = False
_lock = threading.RLock()
_open_cache: list | None = None      # الصفقات المفتوحة (نفس القواميس تُمرَّر للمعالجة وتُحدَّث بعد كل كتابة ناجحة)
_open_slot = -1
_open_stale = True                   # True = أعد القراءة من Neon عند أول طلب
_dirty_ckpt: set = set()             # صفقات تقدّم last_candle_ts لها في الذاكرة فقط
_pending_flag: bool | None = None    # None = مجهول، True = يوجد تنبيه معلّق، False = لا يوجد
_pending_slot = -1
_buy_cache: dict = {}                # days -> (slot, rows)
_UPDATABLE = {"tp1_hit", "tp2_hit", "tp3_hit", "last_candle_ts", "status", "closed_reason", "filled", "fill_ts",
              "result", "result_ts", "min_low"}
_MAX_ALERT_ATTEMPTS = 60   # ~60 دورة (≈ ساعة) ثم يُعلَّم FAILED ويُسجَّل خطأ


def _db(fn, tag: str = "trades"):
    _nu.count_connection(tag)
    conn = psycopg2.connect(_DATABASE_URL, connect_timeout=5)
    try:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                return fn(cur)
    finally:
        conn.close()


def ensure_trades_schema() -> None:
    global _schema_ready
    if _schema_ready:
        return
    if not _DATABASE_URL:
        log.error("❌ DATABASE_URL غير مضبوط -- تتبع الصفقات معطّل (لا يوجد بديل في الذاكرة).")
        return
    try:
        _db(lambda cur: cur.execute(_SCHEMA_SQL), "trades.schema")
        _schema_ready = True
    except Exception as e:
        log.error(f"❌ تعذّر تهيئة جداول التتبع: {e}")


def add_trade(t: dict) -> bool:
    """يحفظ الصفقة في Neon. يُرجع True عند النجاح، وإلا False."""
    ensure_trades_schema()
    if not _DATABASE_URL:
        return False

    def _ins(cur):
        cur.execute(
            """INSERT INTO active_trades
                   (symbol, entry, sl, tp1, tp2, tp3, message_id, start_candle_ts, filled,
                    source, strategy_name, setup_type, market_regime, score, risk_usdt, position_usdt, signal_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (t["symbol"], t["entry"], t["sl"], t["tp1"], t["tp2"], t.get("tp3"),
             t.get("message_id"), t["start_candle_ts"], not bool(t.get("entry_is_limit")),
             t.get("source", "SMC"), t.get("strategy_name"), t.get("setup_type"), t.get("market_regime"),
             t.get("score"), t.get("risk_usdt"), t.get("position_usdt"), t.get("signal_id")),
        )
    global _open_stale
    try:
        _db(_ins, "trades.add")
    except Exception as e:
        log.error(f"{t['symbol']}: فشل حفظ الصفقة في Neon ({e})")
        return False
    with _lock:
        _open_stale = True      # صفقة جديدة: تُقرأ (بمعرّفها) من Neon عند الدورة القادمة
        _buy_cache.clear()
    return True


def fetch_strategy_stats() -> list:
    ensure_trades_schema()
    if not _DATABASE_URL:
        return []

    def _sel(cur):
        cur.execute("SELECT * FROM strategy_stats ORDER BY strategy")
        return [dict(r) for r in cur.fetchall()]
    return _db(_sel, "trades.stats")


def open_trades() -> list:
    global _open_cache, _open_slot, _open_stale
    ensure_trades_schema()
    if not _DATABASE_URL:
        return []

    with _lock:
        slot = _nu.current_slot()
        if _open_cache is not None and not _open_stale and _open_slot == slot:
            return list(_open_cache)   # بلا اتصال
        dirty = {t["id"]: t["last_candle_ts"] for t in (_open_cache or [])
                 if t["id"] in _dirty_ckpt and t.get("last_candle_ts")}

        def _sel(cur):
            for tid, ts in dirty.items():     # نكتب نقاط التقدّم المؤجَّلة في نفس الاتصال
                cur.execute("UPDATE active_trades SET last_candle_ts = %s WHERE id = %s", (ts, tid))
            cur.execute("SELECT * FROM active_trades WHERE status = 'OPEN' ORDER BY id")
            return [dict(r) for r in cur.fetchall()]
        try:
            rows = _db(_sel, "trades.open")
        except Exception as e:
            log.warning(f"فشل قراءة الصفقات النشطة من Neon: {e}")
            return list(_open_cache or [])
        for tid in dirty:
            _dirty_ckpt.discard(tid)
        _open_cache = rows
        _open_slot = slot
        _open_stale = False
        return list(rows)


def fetch_buy_trades(days: float | None = 8) -> list:
    """صفقات محرك Spot Buy الجديد فقط (source='BUY_ENGINE'): المفتوحة دائمًا + المغلقة خلال آخر days يوم (None = الكل)."""
    ensure_trades_schema()
    if not _DATABASE_URL:
        return []

    with _lock:
        hit = _buy_cache.get(days)
        if hit is not None and hit[0] == _nu.current_slot():
            return [dict(r) for r in hit[1]]   # بلا اتصال (تُبطَل عند أي كتابة)

    def _sel(cur):
        if days is None:
            cur.execute("SELECT * FROM active_trades WHERE source = 'BUY_ENGINE' ORDER BY id")
        else:
            cur.execute(
                "SELECT * FROM active_trades WHERE source = 'BUY_ENGINE' AND "
                "(status = 'OPEN' OR closed_at IS NULL OR closed_at > now() - (%s * interval '1 day')) ORDER BY id",
                (float(days),),
            )
        return [dict(r) for r in cur.fetchall()]
    try:
        rows = _db(_sel, "trades.buy_rows")
    except Exception as e:
        log.warning(f"فشل قراءة صفقات المحرك الجديد من Neon: {e}")
        with _lock:
            hit = _buy_cache.get(days)
        return [dict(r) for r in hit[1]] if hit is not None else []
    with _lock:
        _buy_cache[days] = (_nu.current_slot(), rows)
    return [dict(r) for r in rows]


def _apply(trade: dict, fields: dict, alerts: list | None = None) -> bool:
    """
    معاملة واحدة: تحديث الصفقة + إدراج تنبيهاتها PENDING. إمّا يُحفظ الكل أو لا شيء،
    فلا يضيع تنبيه ولا يتكرر بسبب فشل جزئي. يُرجع True عند النجاح.
    """
    fields = {k: v for k, v in fields.items() if k in _UPDATABLE}
    alerts = alerts or []
    if not _DATABASE_URL or (not fields and not alerts):
        return bool(_DATABASE_URL)

    def _tx(cur):
        if fields:
            cols = ", ".join(f"{k} = %s" for k in fields)
            if fields.get("status") == "CLOSED":
                cols += ", closed_at = now()"   # وقت الإغلاق: يلزم لحدود الخسارة اليومية/الأسبوعية في المحرك الجديد
            cur.execute(f"UPDATE active_trades SET {cols} WHERE id = %s", (*fields.values(), trade["id"]))
        for a in alerts:
            cur.execute(
                """INSERT INTO trade_alerts
                       (trade_id, symbol, kind, level, price, note, breakeven, reply_to)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (trade["id"], trade["symbol"], a["kind"], a.get("level"), a["price"],
                 a.get("note"), bool(a.get("breakeven")), trade.get("message_id")),
            )
    global _pending_flag
    try:
        _db(_tx, "trades.apply")
    except Exception as e:
        log.warning(f"{trade['symbol']}: فشل حفظ تحديث الصفقة في Neon ({e}) -- ستُعاد المعالجة في الدورة القادمة.")
        return False
    with _lock:
        trade.update(fields)             # تحديث نسخة الذاكرة بعد النجاح (هي نفسها المستخدمة في المعالجة)
        if fields.get("status") == "CLOSED":
            _dirty_ckpt.discard(trade.get("id"))
            if _open_cache is not None:
                _open_cache[:] = [x for x in _open_cache if x.get("id") != trade.get("id")]
        if alerts:
            _pending_flag = True
        _buy_cache.clear()
    return True


def _to_utc(ts) -> pd.Timestamp:
    t = pd.Timestamp(ts)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


def _closed_candles_after(df, after_ts):
    """الشموع المغلقة فقط (فتحها + 15 دقيقة <= الآن) والأحدث من after_ts."""
    idx = df.index
    if getattr(idx, "tz", None) is None:
        idx = idx.tz_localize("UTC")
    closed = (idx + pd.Timedelta(minutes=Config.BAR_MINUTES_15M)) <= pd.Timestamp.now(tz="UTC")
    return df[closed & (idx > _to_utc(after_ts))]


def _checkpoint(t: dict, last_ts: str) -> None:
    with _lock:
        t["last_candle_ts"] = last_ts
        if t.get("id") is not None:
            _dirty_ckpt.add(t["id"])


def flush_checkpoints() -> None:
    """يكتب نقاط تقدّم الشموع المؤجَّلة (يُستدعى عند الإيقاف)."""
    if not _DATABASE_URL:
        return
    with _lock:
        dirty = {t["id"]: t["last_candle_ts"] for t in (_open_cache or [])
                 if t["id"] in _dirty_ckpt and t.get("last_candle_ts")}
    if not dirty:
        return

    def _upd(cur):
        for tid, ts in dirty.items():
            cur.execute("UPDATE active_trades SET last_candle_ts = %s WHERE id = %s", (ts, tid))
    try:
        _db(_upd, "trades.ckpt")
        with _lock:
            for tid in dirty:
                _dirty_ckpt.discard(tid)
    except Exception as e:
        log.warning(f"فشل حفظ نقاط تقدّم الشموع: {e}")


_nu.register_flush(flush_checkpoints)


def _process_candles(t: dict, candles) -> None:
    entry, sl = float(t["entry"]), float(t["sl"])
    be_mode = getattr(Config, "BREAKEVEN_MODE", "NONE") == "IMMEDIATE"

    levels = [("TP1", float(t["tp1"]), "tp1_hit")]
    track_low = t.get("source") == "REVERSAL"
    if not track_low or float(t["tp2"]) > float(t["tp1"]):   # الانعكاس: هدف واحد إن تساويا
        levels.append(("TP2", float(t["tp2"]), "tp2_hit"))
    if t.get("tp3") is not None:
        levels.append(("TP3", float(t["tp3"]), "tp3_hit"))
    flags = {k: bool(t.get(k)) for _, _, k in levels}
    filled = bool(t.get("filled", True))     # False = إشارة بسعر دخول Limit لم يُلمس بعد
    last_ts = None

    for ts, row in candles.iterrows():
        last_ts = str(ts)
        high, low = float(row["high"]), float(row["low"])

        # ---- إشارة Limit لم تُملأ بعد ----
        if not filled:
            if low <= entry:
                # عاد السعر لمستوى الدخول: الصفقة مفعّلة. في شمعة التنفيذ لا تُحتسب الأهداف
                # (ترتيب الحركة داخل الشمعة مجهول)، ويُعتمد الوقف إن لُمس (الأحوط).
                stopped = low <= sl
                fields = {"filled": True, "fill_ts": last_ts, "last_candle_ts": last_ts}
                alerts = [{"kind": "FILL", "price": entry}]
                if track_low:
                    fields["min_low"] = low
                if stopped:
                    fields.update(status="CLOSED", closed_reason="SL", result="LOSS", result_ts=last_ts)
                    alerts.append({"kind": "SL", "price": sl, "breakeven": False})
                if not _apply(t, fields, alerts):
                    return   # لم يُحفظ شيء: تُعاد معالجة هذه الشمعة في الدورة القادمة
                if stopped:
                    return
                filled = True
                continue
            if high >= float(t["tp1"]):
                # بلغ السعر TP1 دون أن يعود لمستوى الدخول: الفرصة فاتت
                _apply(t, {"status": "CLOSED", "closed_reason": "MISSED", "last_candle_ts": last_ts,
                           "result": "NOT_ENTERED", "result_ts": last_ts},
                       [{"kind": "MISSED", "price": float(t["tp1"])}])
                return
            continue

        # ---- صفقة مفعّلة (المنطق السابق كما هو) ----
        # الوقف الساري في بداية الشمعة: بعد TP1 ينتقل للدخول (BE) إن كان مفعّلًا.
        # شمعة تلمس الوقف والهدف معًا: يُعتمد الوقف أولًا (الأحوط).
        be_active = be_mode and flags["tp1_hit"]
        stop = entry * (1 + getattr(Config, "BREAKEVEN_OFFSET_PCT", 0.25) / 100) if be_active else sl
        fields: dict = {}
        alerts: list = []
        new_flags = dict(flags)
        finished = False
        if track_low and low < float(t.get("min_low") or entry):
            fields["min_low"] = low

        if low <= stop:
            fields.update(status="CLOSED", closed_reason="BE" if be_active else "SL")
            # النتيجة: بلغت TP1 قبل هذا الوقف؟ SUCCESS (تبقى) وإلا LOSS. لا تُعدَّل نتيجة SUCCESS محسومة سابقًا.
            res = "SUCCESS" if flags["tp1_hit"] else "LOSS"
            if t.get("result") != res:
                fields.update(result=res, result_ts=last_ts)
            alerts.append({"kind": "SL", "price": stop, "breakeven": be_active})
            finished = True
        else:
            for lvl, price, key in levels:
                if not new_flags[key] and high >= price:
                    new_flags[key] = True
                    fields[key] = True
                    if key == "tp1_hit" and t.get("result") != "SUCCESS":
                        fields.update(result="SUCCESS", result_ts=last_ts)   # أول هدف تحقق قبل الوقف
                    note = "انقل الوقف إلى سعر الدخول (Breakeven)" if (be_mode and lvl == "TP1" and len(levels) > 1) else None
                    alerts.append({"kind": "TP", "level": lvl, "price": price, "note": note})
            if new_flags[levels[-1][2]]:
                fields.update(status="CLOSED", closed_reason="ALL_TARGETS")
                finished = True

        if fields:
            fields["last_candle_ts"] = last_ts
            if not _apply(t, fields, alerts):
                return   # لم يُحفظ شيء: تُعاد معالجة هذه الشمعة بالكامل في الدورة القادمة
            flags = new_flags
        if finished:
            return

    # ---- انتهاء صلاحية إشارة Limit التي لم تُملأ ----
    if not filled:
        hours = float(getattr(Config, "SIGNAL_UNFILLED_EXPIRY_HOURS", 24))
        if hours > 0 and t.get("created_at") is not None:
            age_h = (pd.Timestamp.now(tz="UTC") - _to_utc(t["created_at"])).total_seconds() / 3600.0
            if age_h > hours:
                fields = {"status": "CLOSED", "closed_reason": "UNFILLED_EXPIRED", "result": "NOT_ENTERED"}
                if last_ts is not None:
                    fields["last_candle_ts"] = last_ts
                _apply(t, fields, [{"kind": "UNFILLED_EXPIRED", "price": entry}])
                return

    if last_ts is not None:
        _checkpoint(t, last_ts)   # في الذاكرة فقط؛ يُكتب لـNeon مرة كل نافذة أو عند الإيقاف

def _scan_open_trades(exchange) -> None:
    trades = open_trades()
    if not trades:
        return
    bar = pd.Timedelta(minutes=Config.BAR_MINUTES_15M)
    for t in trades:
        symbol = t["symbol"]
        try:
            after_ts = t.get("last_candle_ts") or t["start_candle_ts"]
            missing = int((pd.Timestamp.now(tz="UTC") - _to_utc(after_ts)) / bar) + 3
            if missing > 1000:
                log.warning(f"{symbol}: فجوة {missing} شمعة تتجاوز حد Binance (1000) -- قد تفوت شموع قديمة.")
            df = exchange.fetch_ohlcv_df(symbol, "15m", limit=min(1000, max(5, missing)))
            new = _closed_candles_after(df, after_ts)
            _process_candles(t, new)   # حتى بلا شموع جديدة: يفحص انتهاء صلاحية إشارات Limit غير المملوءة
       
        except ExchangeBackoffError:
            raise
        except Exception as e:
            log.warning(f"{symbol}: خطأ أثناء تتبع الصفقة ({e})")


def _set_alert(alert_id: int, status: str, attempts: int | None = None) -> bool:
    def _upd(cur):
        if attempts is None:
            cur.execute("UPDATE trade_alerts SET status = %s WHERE id = %s", (status, alert_id))
        else:
            cur.execute("UPDATE trade_alerts SET status = %s, attempts = %s WHERE id = %s",
                        (status, attempts, alert_id))
    try:
        _db(_upd, "trades.alert_status")
        return True
    except Exception as e:
        log.warning(f"فشل تحديث حالة التنبيه {alert_id}: {e}")
        return False


def flush_pending_alerts(notifier) -> None:
    """
    يرسل كل التنبيهات PENDING بالترتيب. عند فشل الإرسال يبقى التنبيه PENDING ويُعاد
    في الدورة التالية، ولا يُرسَل أي تنبيه لاحق لنفس الصفقة قبله (حفاظًا على الترتيب).
    ضمان "مرة واحدة على الأقل": إن نجح الإرسال وفشل تعليمه SENT فقد يتكرر نادرًا.
    """
    global _pending_flag, _pending_slot
    ensure_trades_schema()
    if not _DATABASE_URL:
        return
    with _lock:
        slot = _nu.current_slot()
        if _pending_flag is False and _pending_slot == slot:
            return   # لا تنبيهات معلّقة: بلا اتصال

    def _sel(cur):
        cur.execute("SELECT * FROM trade_alerts WHERE status = 'PENDING' ORDER BY id")
        return [dict(r) for r in cur.fetchall()]
    try:
        rows = _db(_sel, "trades.alerts")
    except Exception as e:
        log.warning(f"فشل قراءة التنبيهات المعلّقة: {e}")
        return

    left = False   # هل بقي تنبيه PENDING بعد هذه الجولة؟
    blocked: set = set()
    for a in rows:
        if a["trade_id"] in blocked:
            left = True
            continue
        if a["kind"] == "TP":
            ok = notifier.send_tp_hit(a["symbol"], a["level"], a["price"], a["reply_to"], note=a["note"] or "")
        elif a["kind"] == "FILL":
            ok = notifier.send_entry_filled(a["symbol"], a["price"], a["reply_to"])
        elif a["kind"] == "MISSED":
            ok = notifier.send_signal_missed(a["symbol"], a["price"], a["reply_to"])
        elif a["kind"] == "UNFILLED_EXPIRED":
            ok = notifier.send_signal_unfilled_expired(a["symbol"], a["price"], a["reply_to"])
        else:
            ok = notifier.send_sl_hit(a["symbol"], a["price"], a["reply_to"], breakeven=bool(a["breakeven"]))
        if ok:
            if not _set_alert(a["id"], "SENT"):
                left = True
            continue
        attempts = int(a["attempts"]) + 1
        if attempts >= _MAX_ALERT_ATTEMPTS:
            if not _set_alert(a["id"], "FAILED", attempts):
                left = True
            log.error(f"{a['symbol']}: تعذّر إرسال تنبيه {a['level'] or a['kind']} بعد {attempts} محاولة -- أُسقط.")
        else:
            _set_alert(a["id"], "PENDING", attempts)
            blocked.add(a["trade_id"])
            left = True
            log.warning(f"{a['symbol']}: فشل إرسال تنبيه {a['level'] or a['kind']} (محاولة {attempts}) -- سيُعاد.")

    with _lock:
        _pending_flag = left
        _pending_slot = slot


def check_active_trades(exchange, notifier) -> None:
    """يتابع الصفقات المفتوحة، ثم يرسل التنبيهات المعلّقة (دائمًا، حتى لو لا توجد صفقات مفتوحة)."""
    try:
        _scan_open_trades(exchange)
    finally:
        flush_pending_alerts(notifier)
