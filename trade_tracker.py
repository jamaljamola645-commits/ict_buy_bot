from __future__ import annotations
import logging
import os

import pandas as pd
import psycopg2
from psycopg2.extras import RealDictCursor

from config import Config
from exchange_client import ExchangeBackoffError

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
"""

_schema_ready = False
_mem_trades: dict = {}
_mem_seq = 0
_UPDATABLE = {"tp1_hit", "tp2_hit", "tp3_hit", "last_candle_ts", "status", "closed_reason"}


def _db(fn):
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
        log.warning("⚠️ DATABASE_URL غير مضبوط -- الصفقات النشطة ستُحفظ في الذاكرة فقط (تضيع عند إعادة التشغيل).")
        _schema_ready = True
        return
    try:
        _db(lambda cur: cur.execute(_SCHEMA_SQL))
        _schema_ready = True
    except Exception as e:
        log.warning(f"⚠️ تعذّر تهيئة جدول active_trades: {e}")


def add_trade(t: dict) -> None:
    global _mem_seq
    ensure_trades_schema()
    if _DATABASE_URL:
        def _ins(cur):
            cur.execute(
                """INSERT INTO active_trades
                       (symbol, entry, sl, tp1, tp2, tp3, message_id, start_candle_ts)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (t["symbol"], t["entry"], t["sl"], t["tp1"], t["tp2"], t.get("tp3"),
                 t.get("message_id"), t["start_candle_ts"]),
            )
        try:
            _db(_ins)
            return
        except Exception as e:
            log.warning(f"{t['symbol']}: فشل حفظ الصفقة في Neon ({e}) -- حفظ في الذاكرة كبديل.")
    _mem_seq -= 1   # معرّفات سالبة = صفقات الذاكرة، لتمييزها عن معرّفات Neon
    _mem_trades[_mem_seq] = {**t, "id": _mem_seq, "tp1_hit": False, "tp2_hit": False,
                             "tp3_hit": False, "status": "OPEN", "last_candle_ts": None}


def open_trades() -> list:
    ensure_trades_schema()
    rows: list = []
    if _DATABASE_URL:
        def _sel(cur):
            cur.execute("SELECT * FROM active_trades WHERE status = 'OPEN' ORDER BY id")
            return [dict(r) for r in cur.fetchall()]
        try:
            rows = _db(_sel)
        except Exception as e:
            log.warning(f"فشل قراءة الصفقات النشطة من Neon: {e}")
    rows += [dict(t) for t in _mem_trades.values() if t["status"] == "OPEN"]
    return rows


def update_trade(trade_id: int, **fields) -> None:
    fields = {k: v for k, v in fields.items() if k in _UPDATABLE}
    if not fields:
        return
    if trade_id < 0:
        _mem_trades.get(trade_id, {}).update(fields)
        return
    cols = ", ".join(f"{k} = %s" for k in fields)

    def _upd(cur):
        cur.execute(f"UPDATE active_trades SET {cols} WHERE id = %s", (*fields.values(), trade_id))
    try:
        _db(_upd)
    except Exception as e:
        log.warning(f"فشل تحديث الصفقة {trade_id}: {e}")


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


def _process_candles(t: dict, candles, notifier) -> None:
    tid, symbol = t["id"], t["symbol"]
    entry, sl = float(t["entry"]), float(t["sl"])
    reply_to = t.get("message_id")
    be_mode = getattr(Config, "BREAKEVEN_MODE", "NONE") == "IMMEDIATE"

    levels = [("TP1", float(t["tp1"]), "tp1_hit"), ("TP2", float(t["tp2"]), "tp2_hit")]
    if t.get("tp3") is not None:
        levels.append(("TP3", float(t["tp3"]), "tp3_hit"))
    flags = {k: bool(t.get(k)) for _, _, k in levels}
    last_ts = None

    for ts, row in candles.iterrows():
        last_ts = str(ts)
        high, low = float(row["high"]), float(row["low"])

        be_active = be_mode and flags["tp1_hit"]
        stop = entry if be_active else sl
        if low <= stop:
            update_trade(tid, status="CLOSED", closed_reason="BE" if be_active else "SL", last_candle_ts=last_ts)
            notifier.send_sl_hit(symbol, stop, reply_to, breakeven=be_active)
            return

        for lvl, price, key in levels:
            if not flags[key] and high >= price:
                flags[key] = True
                update_trade(tid, **{key: True})
                note = "انقل الوقف إلى سعر الدخول (Breakeven)" if (be_mode and lvl == "TP1") else ""
                notifier.send_tp_hit(symbol, lvl, price, reply_to, note=note)

        if flags[levels[-1][2]]:
            update_trade(tid, status="CLOSED", closed_reason="ALL_TARGETS", last_candle_ts=last_ts)
            return

    if last_ts is not None:
        update_trade(tid, last_candle_ts=last_ts)


def check_active_trades(exchange, notifier) -> None:
    trades = open_trades()
    if not trades:
        return
    max_age_h = float(getattr(Config, "ACTIVE_TRADE_MAX_AGE_HOURS", 48))
    limit = min(1000, int(max_age_h * 4) + 8)
    for t in trades:
        symbol = t["symbol"]
        try:
            age_h = (pd.Timestamp.now(tz="UTC") - _to_utc(t["start_candle_ts"])).total_seconds() / 3600.0
            if age_h > max_age_h:
                update_trade(t["id"], status="EXPIRED", closed_reason="max_age")
                log.info(f"{symbol}: أُغلق تتبع الصفقة (تجاوزت {max_age_h:.0f} ساعة دون TP/SL)")
                continue
            df = exchange.fetch_ohlcv_df(symbol, "15m", limit=limit)
            new = _closed_candles_after(df, t.get("last_candle_ts") or t["start_candle_ts"])
            if new.empty:
                continue
            _process_candles(t, new, notifier)
        except ExchangeBackoffError:
            raise
        except Exception as e:
            log.warning(f"{symbol}: خطأ أثناء تتبع الصفقة ({e})")
