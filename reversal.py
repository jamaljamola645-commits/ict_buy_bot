"""
reversal.py
===========
استراتيجية "كسر ثم إعادة اختبار" لشمعة القاع على فريم الساعة (اختبارية).

1) هبوط، ثم شمعة ساعة حمراء كبيرة بحجم عالٍ تصنع قاعًا محليًا -> مراقبة فقط.
   مستوى التأكيد = أعلى جسم هذه الشمعة (سعر افتتاحها).
2) تأكيد: خلال REVERSAL_CONFIRM_MAX_CANDLES شمعة تغلق شمعة خضراء بجسم كبير وحجم جيد فوق المستوى.
3) دخول: أمر Limit عند المستوى نفسه (انتظار عودة السعر لاختباره).
4) الوقف تحت أدنى قاع، والهدف أقرب قمة ساعة (بهامش) وبحد أقصى REVERSAL_MAX_TARGET_PCT.

لا توجد أي بوابة منع (BTC / breadth / صدمة / سيولة / RR / مخاطرة): بيئة السوق تُسجَّل فقط.
الإشارة HIGH RISK دائمًا ولا تُمرَّر للتنفيذ التلقائي.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from config import Config
from indicators import atr
from risk_engine import compute_blended_net_rr
from signal_engine import compute_macro_warnings


def _cfg(name: str, default):
    return getattr(Config, name, default)


def _volume_ratio(df, i: int) -> float | None:
    base = df["volume"].iloc[max(0, i - _cfg("REVERSAL_VOLUME_LOOKBACK", 96)): i]
    if len(base) < 48 or not base.median() > 0:
        return None
    return float(df["volume"].iloc[i]) / float(base.median())


# ----------------------------------------------------------------------
# 1) شمعة القاع
# ----------------------------------------------------------------------
def detect_reversal_candle(df_1h, i: int | None = None) -> dict | None:
    """يفحص الشمعة i (الافتراضي: آخر شمعة مغلقة): هل هي شمعة حمراء كبيرة صنعت قاعًا بعد هبوط؟"""
    if df_1h is None or len(df_1h) < 50:
        return None
    i = len(df_1h) - 1 if i is None else i
    if i < 49:
        return None

    o, h, l, c = (float(df_1h[k].iloc[i]) for k in ("open", "high", "low", "close"))
    atr_prev = float(atr(df_1h.iloc[:i], 14).iloc[-1])    # ATR قبل الشمعة كي لا تضخّم مقياسها
    if not (atr_prev > 0) or not (c < o):
        return None
    body_atr = (o - c) / atr_prev
    if body_atr < _cfg("REVERSAL_MIN_BODY_ATR", 0.8):
        return None

    lows = df_1h["low"].iloc[max(0, i - _cfg("REVERSAL_LOCAL_LOW_CANDLES", 8)): i]
    if l > float(lows.min()):
        return None

    high = float(df_1h["high"].iloc[max(0, i - _cfg("REVERSAL_DROP_LOOKBACK", 48)): i + 1].max())
    drop_pct = (high - l) / high * 100.0
    if drop_pct < _cfg("REVERSAL_MIN_DROP_PCT", 5.0):
        return None

    vol = _volume_ratio(df_1h, i)
    if vol is None or vol < _cfg("REVERSAL_MIN_VOLUME_RATIO", 1.5):
        return None

    return {"candle_ts": str(df_1h.index[i]), "level": o, "low": l, "atr": atr_prev,
            "body_atr": body_atr, "volume_ratio": vol, "drop_pct": drop_pct}


# ----------------------------------------------------------------------
# 2) المراقبة حتى التأكيد
# ----------------------------------------------------------------------
def new_watch(det: dict) -> dict:
    return dict(det, v=2, last_ts=det["candle_ts"])


def update_watch(w: dict, df_1h) -> tuple[str, dict | None]:
    """
    يعالج الشموع الأحدث من آخر شمعة عولجت (يُحدّث w في مكانه).
    يُرجع ("watching"|"expired"|"confirmed", det). التأكيد يُقبل من آخر شمعة فقط (لا إشارة متأخرة).
    """
    max_wait = pd.Timedelta(hours=_cfg("REVERSAL_CONFIRM_MAX_CANDLES", 12))
    for i in np.flatnonzero(df_1h.index > pd.Timestamp(w["last_ts"])):
        i = int(i)
        ts = df_1h.index[i]
        o, h, l, c = (float(df_1h[k].iloc[i]) for k in ("open", "high", "low", "close"))
        w["last_ts"] = str(ts)

        newer = detect_reversal_candle(df_1h, i)
        if newer:                                   # شمعة قاع أحدث تحل محل السابقة
            w.update(new_watch(newer))
            continue
        if ts - pd.Timestamp(w["candle_ts"]) > max_wait:
            return "expired", None
        w["low"] = min(w["low"], l)                 # القاع قد تصنعه شموع لاحقة

        vol = _volume_ratio(df_1h, i)
        if (c > w["level"] and c > o
                and (c - o) >= _cfg("REVERSAL_CONFIRM_MIN_BODY_RATIO", 0.5) * (h - l)
                and vol is not None and vol >= _cfg("REVERSAL_CONFIRM_MIN_VOLUME_RATIO", 1.2)):
            if i != len(df_1h) - 1:
                return "expired", None
            return "confirmed", dict(w, confirm_ts=str(ts), confirm_close=c, confirm_volume_ratio=vol)
    return "watching", None


# ----------------------------------------------------------------------
# 3) الهدف: أقرب قمة ساعة
# ----------------------------------------------------------------------
def compute_target(df_1h, entry: float, last_close: float) -> tuple[float, str] | None:
    """
    أقرب قمة (أعلى من شمعتين على كل جانب) ناقص هامش، بحد أقصى REVERSAL_MAX_TARGET_PCT.
    يُرجع None إن كان السعر قد بلغ الهدف أصلًا.
    """
    highs = df_1h["high"].to_numpy(dtype=float)
    margin = 1 - _cfg("REVERSAL_TARGET_MARGIN_PCT", 0.2) / 100.0
    floor = max(last_close, entry * (1 + _cfg("REVERSAL_MIN_TARGET_PCT", 0.5) / 100.0))
    peaks = [highs[k] * margin for k in range(2, len(highs) - 2)
             if highs[k] == highs[k - 2: k + 3].max() and highs[k] * margin > floor]
    cap = entry * (1 + _cfg("REVERSAL_MAX_TARGET_PCT", 3.0) / 100.0)
    if peaks and min(peaks) <= cap:
        return float(min(peaks)), "swing_high"
    return (cap, "max_pct") if cap > last_close else None


# ----------------------------------------------------------------------
# 4) بناء الإشارة
# ----------------------------------------------------------------------
def build_reversal_signal(symbol: str, det: dict, df_1h, regime: dict, breadth: dict) -> dict:
    regime = regime if isinstance(regime, dict) else {}
    breadth = breadth if isinstance(breadth, dict) else {}

    entry = float(det["level"])
    sl = float(det["low"]) - _cfg("REVERSAL_SL_BUFFER_ATR", 0.30) * det["atr"]
    if not 0 < sl < entry:
        return {"rejected": True, "reason": "invalid_risk_non_positive", "is_reversal": True}
    target = compute_target(df_1h, entry, det["confirm_close"])
    if not target:
        return {"rejected": True, "reason": "target_already_reached", "is_reversal": True}
    tp, tp_source = target

    return {
        "rejected": False,
        "is_reversal": True,
        "is_high_risk": True,
        "symbol": symbol,
        "entry": entry, "sl": sl,
        "tp1": tp, "tp2": tp,                       # هدف واحد: المتتبع يتجاهل TP2 المساوي لـTP1
        "tp_source": tp_source,
        "risk_pct": round((entry - sl) / entry * 100.0, 2),
        "reward_pct": round((tp - entry) / entry * 100.0, 2),
        "net_rr": compute_blended_net_rr(entry=entry, sl=sl, tp1=tp, tp2=tp, spread_pct=0.0,
                                         execution_impact_pct=0.0, tp1_close_pct=100.0),   # للمعلومة فقط
        "rating": "REVERSAL",
        "score": None,
        "entry_zone_type": "REVERSAL",
        "reversal": {k: det[k] for k in ("candle_ts", "confirm_ts", "level", "low", "drop_pct",
                                          "body_atr", "volume_ratio", "confirm_volume_ratio")},
        "rvol": det["confirm_volume_ratio"],
        "macro_warnings": compute_macro_warnings(regime, breadth),
        "btc_regime_status": (
            "SHOCK" if regime.get("shock")
            else ("RECOVERY" if regime.get("recovery_mode")
                  else ("OK" if regime.get("trend_ok") and regime.get("vol_regime_ok") else "NOT_ACCEPTABLE"))
        ),
        "breadth_pct": breadth.get("breadth_pct", 0.0),
        "confirmation_method": "h1_close_above_bottom_candle_body_then_retest",
    }
