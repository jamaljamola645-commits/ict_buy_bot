"""
reversal.py
===========
المرحلة 3: إشارة انعكاس بعد هبوط حاد -- مسار مستقل عن Sweep->Displacement->Zone.

الفكرة: عملة هبطت/صحّحت بحدّة، ثم ظهرت شمعة 15M مغلقة تُظهر رفضًا واضحًا:
    1) ذيل سفلي طويل (نسبةً لمدى الشمعة وللـATR)
    2) شمعة خضراء تُغلق في نصفها العلوي
    3) حجم أعلى بوضوح من المعتاد
    4) تقع في قاع محلي بعد هبوط حاد (مقيس بالـATR لا بنسبة ثابتة)، والعملة كانت هابطة
       فعلًا قبل شمعة الرفض (لا يكفي ذيل ضخم في شمعة واحدة)
شمعة الرفض لا تُشترى: تدخل العملة المراقبة، والدخول عند إغلاق شمعة خضراء فوق أعلى شمعة الرفض.
إن صُنع قاع أدنى لا تُلغى المراقبة، ويصبح مستوى التأكيد أعلى الشمعة التي صنعت القاع الجديد.
الإشارة تُوسَم دائمًا HIGH RISK.

كل القيم تُقرأ من Config عبر getattr بقيم افتراضية (فرضيات مبدئية تحتاج معايرة).
بوابة اتجاه 4H لا تُطبَّق هنا (الانعكاس عكس الاتجاه بطبيعته) وتُعرض كمعلومة فقط؛
بقية البوابات (صدمة BTC، بيئة السوق، سيولة الأصل، Net RR، أقصى مخاطرة) تبقى.
"""

from __future__ import annotations
import logging

import numpy as np
import pandas as pd

from config import Config
from indicators import atr
from risk_engine import compute_blended_net_rr
from signal_engine import compute_macro_warnings, illiquid_allowed

try:                                    # المرحلة 1
    from key_levels import zone_level_context, describe_context_ar
except ImportError:
    zone_level_context = describe_context_ar = None
try:                                    # المرحلة 2
    from key_levels import historical_low_status, describe_historical_low_ar
except ImportError:
    historical_low_status = describe_historical_low_ar = None

log = logging.getLogger("ICT-Buy-Bot.reversal")


def _cfg(name: str, default):
    return getattr(Config, name, default)


# ----------------------------------------------------------------------
# 1) اكتشاف شمعة الرفض بعد هبوط حاد (على آخر شمعة مغلقة فقط)
# ----------------------------------------------------------------------
def detect_reversal_candle(df_15m) -> dict | None:
    """
    يفحص آخر شمعة مغلقة في df_15m. يُرجع تفاصيل الاكتشاف أو None.
    لا يحتاج أي طلب شبكة (يعتمد على الـdf الذي جُلب أصلًا للمسح الدوري).
    """
    if df_15m is None or len(df_15m) < 40:
        return None

    n = len(df_15m)
    i = n - 1
    a = atr(df_15m, 14)
    # ATR ما قبل شمعة الرفض: كي لا تضخّم الشمعة العنيفة المقياس الذي تُقاس به
    atr_i = float(a.iloc[i - 1]) if a.iloc[i - 1] == a.iloc[i - 1] else 0.0
    if atr_i <= 0:
        return None

    o = float(df_15m["open"].iloc[i]); h = float(df_15m["high"].iloc[i])
    l = float(df_15m["low"].iloc[i]); c = float(df_15m["close"].iloc[i])
    rng = h - l
    if rng <= 0 or not (c > o):                       # شمعة خضراء فقط
        return None

    lower_wick = min(o, c) - l
    wick_ratio = lower_wick / rng
    close_pos = (c - l) / rng
    if wick_ratio < _cfg("REVERSAL_MIN_WICK_RATIO", 0.50):
        return None
    if lower_wick < _cfg("REVERSAL_MIN_WICK_ATR", 1.0) * atr_i:
        return None
    if close_pos < _cfg("REVERSAL_MIN_CLOSE_POSITION", 0.50):
        return None

    highs = df_15m["high"].to_numpy(dtype=float)
    lows = df_15m["low"].to_numpy(dtype=float)
    vols = df_15m["volume"].to_numpy(dtype=float)

    # قاع محلي جديد (لا شمعة أدنى منه ضمن آخر N شموع)
    ll = _cfg("REVERSAL_LOCAL_LOW_CANDLES", 8)
    prior_low = lows[max(0, i - ll): i]
    if len(prior_low) == 0 or l > prior_low.min():
        return None

    # هبوط حاد مقيس بالـATR من أعلى قمة في نافذة الهبوط
    lb = _cfg("REVERSAL_DROP_LOOKBACK", 32)
    win_high = float(highs[max(0, i - lb): i].max())
    drop = win_high - l
    drop_atr = drop / atr_i
    if drop_atr < _cfg("REVERSAL_MIN_DROP_ATR", 6.0):
        return None
    # يجب أن تكون العملة هابطة *قبل* شمعة الرفض (لا شمعة واحدة بذيل ضخم تصنع "الهبوط" بنفسها)
    prior_drop_atr = (win_high - float(df_15m["close"].iloc[i - 1])) / atr_i
    if prior_drop_atr < _cfg("REVERSAL_MIN_PRIOR_DROP_ATR", 3.0):
        return None

    # حجم غير معتاد: نسبة لوسيط حجم الشموع السابقة
    vl = _cfg("REVERSAL_VOLUME_LOOKBACK", 96)
    base_vols = vols[max(0, i - vl): i]
    if len(base_vols) < 48:
        return None
    base = float(np.median(base_vols))
    if base <= 0:
        return None
    vol_ratio = float(vols[i]) / base
    if vol_ratio < _cfg("REVERSAL_MIN_VOLUME_RATIO", 2.0):
        return None

    return {
        "candle_idx": i,
        "candle_ts": str(df_15m.index[i]),
        "open": o, "high": h, "low": l, "close": c,
        "atr": atr_i,
        "wick_ratio": wick_ratio,
        "wick_atr": lower_wick / atr_i,
        "close_position": close_pos,
        "drop_high": win_high,
        "drop_atr": drop_atr,
        "prior_drop_atr": prior_drop_atr,
        "drop_pct": drop / win_high * 100.0 if win_high > 0 else None,
        "volume_ratio": vol_ratio,
    }


# ----------------------------------------------------------------------
# 1ب) المراقبة حتى تأكيد الارتداد
# ----------------------------------------------------------------------
def new_watch(det: dict) -> dict:
    return {"det": det, "low": det["low"], "level": det["high"], "last_ts": det["candle_ts"]}


def update_watch(w: dict, df_15m) -> tuple[str, dict | None]:
    """
    يعالج الشموع المغلقة الأحدث من آخر شمعة عولجت (يُحدّث w في مكانه).
    يُرجع ("expired"|"watching"|"confirmed", det للدخول). التأكيد يُقبل من آخر شمعة فقط (لا دخول متأخر).
    """
    max_age = pd.Timedelta(minutes=15 * _cfg("REVERSAL_WATCH_MAX_CANDLES", 96))
    if df_15m.index[-1] - pd.Timestamp(w["det"]["candle_ts"]) > max_age:
        return "expired", None
    confirmed = None
    for ts, r in df_15m[df_15m.index > pd.Timestamp(w["last_ts"])].iterrows():
        confirmed = None
        if float(r["low"]) < w["low"]:                       # قاع جديد: مستوى تأكيد جديد
            w["low"], w["level"] = float(r["low"]), float(r["high"])
        elif float(r["close"]) > w["level"] and float(r["close"]) > float(r["open"]):
            confirmed = dict(w["det"], close=float(r["close"]), low=w["low"], candle_ts=str(ts))
        w["last_ts"] = str(ts)
    return ("confirmed", confirmed) if confirmed else ("watching", None)


# ----------------------------------------------------------------------
# 2) الأهداف: ارتداد جزئي من الهبوط (TP1/TP2/TP3) بحدود دنيا بالـR
# ----------------------------------------------------------------------
def compute_reversal_targets(entry: float, sl: float, drop_high: float, wick_low: float) -> dict | None:
    """
    TP1 = max(قاع + 38.2% من الهبوط، 1R)
    TP2 = max(قاع + 50%  من الهبوط، TP2_MIN_R)
    TP3 = max(قاع + 61.8% من الهبوط، TP2 + TP3_MIN_GAP_R)
    """
    risk = entry - sl
    rng = drop_high - wick_low
    if risk <= 0 or rng <= 0:
        return None
    tp1 = max(wick_low + _cfg("REVERSAL_TP1_RETR", 0.382) * rng, entry + _cfg("TP1_R_MULTIPLE", 1.0) * risk)
    tp2 = max(wick_low + _cfg("REVERSAL_TP2_RETR", 0.50) * rng, entry + _cfg("TP2_MIN_R", 2.0) * risk)
    tp3 = max(wick_low + _cfg("REVERSAL_TP3_RETR", 0.618) * rng, tp2 + _cfg("TP3_MIN_GAP_R", 1.0) * risk)
    return {"tp1": tp1, "tp2": tp2, "tp3": tp3}


# ----------------------------------------------------------------------
# 3) البوابات (بدون بوابة اتجاه 4H)
# ----------------------------------------------------------------------
def check_reversal_gates(regime: dict, asset_quality: dict, net_rr, risk_pct) -> dict:
    regime = regime if isinstance(regime, dict) else {}
    asset_quality = asset_quality if isinstance(asset_quality, dict) else {}
    gates = {
        "no_btc_shock": not regime.get("shock", True),
        "market_regime_acceptable": (bool(regime.get("trend_ok")) or bool(regime.get("recovery_mode")))
                                    and bool(regime.get("vol_regime_ok")),
        "asset_liquid_enough": bool(asset_quality.get("passed")),
        "net_rr_acceptable": (net_rr is not None) and (net_rr >= Config.MIN_BLENDED_NET_RR),
        "risk_pct_acceptable": (risk_pct is not None) and (risk_pct <= _cfg("REVERSAL_MAX_RISK_PCT", 5.0)),
    }
    # نفس منطق check_hard_gates: بوابتا البيئة العامة تُسقطان الإشارة إلا إن سُمح بـHIGH RISK macro
    if _cfg("ALLOW_HIGH_RISK_MACRO_SIGNALS", False):
        skipped = {"no_btc_shock", "market_regime_acceptable"}
    elif _cfg("REVERSAL_ALLOW_BAD_MACRO", False):
        skipped = {"market_regime_acceptable"}          # الصدمة تبقى حاجزة
    else:
        skipped = set()
    if illiquid_allowed(asset_quality):
        skipped = skipped | {"asset_liquid_enough"}
    required = {k: v for k, v in gates.items() if k not in skipped}
    return {"passed": all(required.values()), "gates": gates, "failed": [k for k, v in required.items() if not v]}


# ----------------------------------------------------------------------
# 4) بناء الإشارة
# ----------------------------------------------------------------------
def build_reversal_signal(
    symbol: str, det: dict, regime: dict, breadth: dict,
    asset_quality: dict, htf_bias: dict | None, key_levels: list | None,
) -> dict:
    regime = regime if isinstance(regime, dict) else {}
    breadth = breadth if isinstance(breadth, dict) else {}
    asset_quality = asset_quality if isinstance(asset_quality, dict) else {}
    htf_bias = htf_bias if isinstance(htf_bias, dict) else {}

    entry = float(det["close"])
    sl = float(det["low"]) - _cfg("REVERSAL_SL_BUFFER_ATR", _cfg("SL_BUFFER_ATR_MULT", 0.30)) * det["atr"]
    risk = entry - sl
    if risk <= 0:
        return {"rejected": True, "reason": "invalid_risk_non_positive", "is_reversal": True}
    risk_pct = risk / entry * 100.0

    targets = compute_reversal_targets(entry, sl, det["drop_high"], det["low"])
    if not targets:
        return {"rejected": True, "reason": "no_reversal_targets", "is_reversal": True}

    tp1_close_pct = _cfg("TP1_CLOSE_PCT_FIB", 50.0)
    spread_pct = asset_quality.get("spread_pct", 0.0)
    impact_pct = asset_quality.get("impact_pct", 0.0)
    net_rr = compute_blended_net_rr(
        entry=entry, sl=sl, tp1=targets["tp1"], tp2=targets["tp2"],
        spread_pct=spread_pct, execution_impact_pct=impact_pct, tp1_close_pct=tp1_close_pct,
    )

    levels_info = {
        "entry": entry, "sl": sl, "tp1": targets["tp1"], "tp2": targets["tp2"], "tp3": targets["tp3"],
        "risk_pct": round(risk_pct, 4), "spread_pct": spread_pct, "impact_pct": impact_pct,
    }
    reversal_info = {
        "candle_ts": det["candle_ts"], "drop_atr": round(det["drop_atr"], 2),
        "drop_pct": round(det["drop_pct"], 2) if det.get("drop_pct") is not None else None,
        "wick_ratio": round(det["wick_ratio"], 3), "wick_atr": round(det["wick_atr"], 2),
        "volume_ratio": round(det["volume_ratio"], 2), "drop_high": det["drop_high"],
    }

    hard = check_reversal_gates(regime, asset_quality, net_rr, risk_pct)
    if not hard["passed"]:
        return {
            "rejected": True, "reason": "reversal_gate_failed", "is_reversal": True,
            "hard_gates": hard, "net_rr": net_rr, "reversal": reversal_info,
            "entry_zone_type": "REVERSAL", **levels_info,
        }

    kl_ctx = (
        zone_level_context(key_levels, det["low"], det["close"], det["low"], det["atr"])
        if (zone_level_context and key_levels) else None
    )
    hist_low = (
        historical_low_status(key_levels, det["low"], det["atr"])
        if (historical_low_status and key_levels) else None
    )

    return {
        "rejected": False,
        "is_reversal": True,
        "is_high_risk": True,                                 # الوسم ثابت لهذا المسار
        "symbol": symbol,
        **levels_info,
        "tp1_close_pct": tp1_close_pct,
        "net_rr": net_rr,
        "rating": "REVERSAL",
        "score": None,
        "entry_zone_type": "REVERSAL",
        "reversal": reversal_info,
        "rvol": reversal_info["volume_ratio"],
        "htf_trend_ok": bool(htf_bias.get("trend_ok")),
        "macro_warnings": compute_macro_warnings(regime, breadth)
                          + ([] if (asset_quality or {}).get("passed") else ["low_liquidity"]),
        "btc_regime_status": (
            "SHOCK" if regime.get("shock")
            else ("RECOVERY" if regime.get("recovery_mode")
                  else ("OK" if regime.get("trend_ok") and regime.get("vol_regime_ok") else "NOT_ACCEPTABLE"))
        ),
        "is_recovery": bool(regime.get("recovery_mode")),
        "breadth_pct": breadth.get("breadth_pct", 0.0),
        "hard_gates": hard,
        "key_level_context": kl_ctx,
        "key_level_note": describe_context_ar(kl_ctx) if (describe_context_ar and kl_ctx) else "",
        "historical_low": hist_low,
        "historical_low_note": describe_historical_low_ar(hist_low) if (describe_historical_low_ar and hist_low) else "",
        "confirmation_method": "close_above_rejection_high",
    }
