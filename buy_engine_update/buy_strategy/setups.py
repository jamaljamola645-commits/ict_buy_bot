"""
buy_strategy/setups.py
======================
الاستراتيجيات الأربع (Spot Buy فقط). كل استراتيجية دالة مستقلة سهلة الاختبار:

    detect_xxx(data: SymbolData, market: MarketState, cfg) -> SetupResult

* الشروط الإلزامية تُفحص أولًا؛ أي فشل => passed=False مع reason واضح (لا يُنقذه تقييم مرتفع).
* كل التحليل على شموع مغلقة فقط (يضمن ذلك الاستدعاء: closed_only في engine) ولا يُستخدم أي مستقبل:
  القمم/القيعان (pivots) تُعتمد فقط بعد اكتمال شموعها اللاحقة.
* التسلسل: 4H سياق/دعم، 1H تحليل العملة والإعداد، 15M تأكيد الدخول.
* الدخول = إغلاق آخر شمعة 15M مغلقة (سعر تقديري). الوقف يُحسب في risk.py من invalidation.
"""

from __future__ import annotations

import logging

import numpy as np
import pandas as pd

from . import ta
from .models import (
    SetupResult, SymbolData, MarketState,
    BULLISH, BEARISH, RANGE, HIGH_VOLATILITY, CRASH, RECOVERY,
    CAPITULATION, RELIEF, RS_BREAKOUT, RANGE_REBOUND,
)
from .signal_scoring import clip01

log = logging.getLogger("ICT-Buy-Bot.buy.setups")

REGIME_FIT = {
    CAPITULATION: {RECOVERY: 1.0, CRASH: 0.8, BEARISH: 0.8, HIGH_VOLATILITY: 0.7, BULLISH: 0.6, RANGE: 0.6},
    RELIEF: {BEARISH: 1.0},
    RS_BREAKOUT: {BULLISH: 1.0, RECOVERY: 0.9, RANGE: 0.7},
    RANGE_REBOUND: {RANGE: 1.0},
}


def _fail(strategy: str, reason: str, **metrics) -> SetupResult:
    return SetupResult(strategy=strategy, passed=False, reason=reason, metrics=metrics)


def _atrs(d: SymbolData):
    a1s = ta.atr(d.df1h, 14)
    a15s = ta.atr(d.df15, 14)
    return a1s, a15s, ta.last_value(a1s), ta.last_value(a15s)


def _post_mask(df: pd.DataFrame, t0: pd.Timestamp) -> np.ndarray:
    return np.asarray(ta._utc_index(df) >= t0)


def _rs_pos(x, lo, span):
    """يحوّل قيمة إلى 0..1 خطيًا: lo -> 0 و lo+span -> 1. None => 0.5 (محايد)."""
    if not ta.finite(x):
        return 0.5
    return clip01((x - lo) / span)


# ======================================================================
# 1) Capitulation Reversal
# ======================================================================
def detect_capitulation(d: SymbolData, m: MarketState, cfg) -> SetupResult:
    S = CAPITULATION
    h1, m15 = d.df1h, d.df15
    a1s, a15s, a1, a15 = _atrs(d)
    if not a1 or not a15:
        return _fail(S, "atr_unavailable")
    vr1 = ta.vol_ratio(h1, 20)
    vr15 = ta.vol_ratio(m15, 20)
    n = len(h1)
    win = int(cfg.CAP_DROP_WINDOW_1H)

    # ---- 1+3) هبوط قوي + ذروة حجم على شمعة 1H ضمن آخر N شمعة ----
    best = None
    for k in range(max(win, n - int(cfg.CAP_CLIMAX_LOOKBACK_1H)), n):
        ak = a1s.iloc[k]
        if not ta.finite(ak) or ak <= 0:
            continue
        wh = float(h1["high"].iloc[k - win:k + 1].max())
        lowk = float(h1["low"].iloc[k])
        drop_atr = (wh - lowk) / float(ak)
        v = vr1.iloc[k]
        if drop_atr < cfg.CAP_MIN_DROP_ATR or not ta.finite(v) or v < cfg.CAP_MIN_VOL_RATIO:
            continue
        if best is None or lowk <= best["lowk"]:
            best = {"k": k, "lowk": lowk, "wh": wh, "drop_atr": drop_atr, "vr": float(v), "ak": float(ak)}
    if best is None:
        return _fail(S, "no_selling_climax")
    k, lowk, wh, ak = best["k"], best["lowk"], best["wh"], best["ak"]

    # ---- 2) السعر عند دعم/قاع سابق (1H قبل نافذة الهبوط، أو 4H) ----
    supports = []
    pre = h1["low"].iloc[max(0, k - 96):max(0, k - win)]
    if len(pre) >= 20:
        supports.append(("prior_1h_low", float(pre.min())))
    if d.df4h is not None and len(d.df4h) >= 30:
        s4 = d.df4h["low"].iloc[-60:-7]
        if len(s4) >= 15:
            supports.append(("prior_4h_low", float(s4.min())))
    tol = cfg.CAP_SUPPORT_TOL_ATR * ak
    # "عند دعم": قريب منه من الجهتين، أو كسره بعمق ثم استعاده بإغلاق 1H فوقه
    near = [(nm, s) for nm, s in supports
            if lowk <= s + tol and (lowk >= s - tol or (h1["close"].iloc[k:] > s).any())]
    if not near:
        return _fail(S, "not_at_support", climax_low=lowk, supports=supports)
    s_name, s_ref = min(near, key=lambda x: abs(lowk - x[1]))

    # ---- 4) رفض سعري: ذيل سفلي واضح أو استعادة مستوى مكسور ----
    ck = h1.iloc[k]
    wick = ta.lower_wick_ratio(ck)
    rej_wick = wick >= cfg.CAP_MIN_WICK_RATIO
    reclaim = bool(lowk < s_ref and (h1["close"].iloc[k:] > s_ref).any())
    if not (rej_wick or reclaim):
        return _fail(S, "no_price_rejection", wick=wick)

    # ---- لا قيعان أدنى بعد الذروة ----
    idx1 = ta._utc_index(h1)
    t_after = idx1[k] + pd.Timedelta(hours=1)
    post15 = m15[_post_mask(m15, t_after)]
    lows_after = []
    if k + 1 < n:
        lows_after.append(float(h1["low"].iloc[k + 1:].min()))
    if len(post15):
        lows_after.append(float(post15["low"].min()))
    low_after = min(lows_after) if lows_after else lowk
    if low_after < lowk - cfg.CAP_LOWER_LOW_TOL_ATR * ak:
        return _fail(S, "lower_low_after_climax", climax_low=lowk, low_after=low_after)
    L = min(lowk, low_after)

    # ---- 5) تأكيد صاعد على 15M ----
    last = m15.iloc[-1]
    if not ta.is_bullish(last):
        return _fail(S, "no_bullish_15m_confirmation")
    lb = int(cfg.CAP_MICRO_LOOKBACK_15M)
    micro_high = float(m15["high"].iloc[-1 - lb:-1].max())
    broke_micro = bool(last["close"] > micro_high)

    idx15 = ta._utc_index(m15)
    start_mask = np.asarray(idx15 >= idx1[k])
    sub_pos = np.flatnonzero(start_mask)
    hl = False
    if len(sub_pos):
        bottom_pos = int(sub_pos[0] + int(np.argmin(m15["low"].to_numpy()[sub_pos])))
        piv = [p for p in ta.swing_lows(m15, 2, 2) if p > bottom_pos]
        hl = any(float(m15["low"].iloc[p]) > L + 0.05 * a15 for p in piv)
    ema20_15 = float(ta.ema(m15["close"], 20).iloc[-1])
    hl_confirmed = bool(hl and last["close"] > ema20_15)
    if not (broke_micro or hl_confirmed):
        return _fail(S, "no_reversal_confirmation", micro_high=micro_high)

    # ---- فلتر BTC/التقلب: انعكاس قوي ومكتمل فقط ----
    strict = bool(m.btc_crash_active or m.regime in (CRASH, HIGH_VOLATILITY))
    if strict:
        if best["vr"] < cfg.CAP_STRICT_VOL_RATIO:
            return _fail(S, "strict_mode_volume_too_low", vr=best["vr"])
        if not (broke_micro and hl_confirmed):
            return _fail(S, "strict_mode_confirmation_incomplete")
        if not m.btc_stabilizing:
            return _fail(S, "strict_mode_btc_not_stabilizing")

    entry = float(last["close"])
    if (entry - L) / a1 > cfg.CAP_MAX_BOUNCE_ATR:
        return _fail(S, "extended_from_low", bounce_atr=(entry - L) / a1)

    rng = wh - L
    targets = [(L + 0.382 * rng, "fib_38.2%"), (L + 0.5 * rng, "fib_50%"),
               (L + 0.618 * rng, "fib_61.8%"), (wh, "drop_origin")]

    rs = ta.relative_strength(h1, d.btc_1h)
    rsi15 = ta.rsi(m15["close"], 14)
    rsi_rise = bool(ta.finite(rsi15.iloc[-1]) and ta.finite(rsi15.iloc[-4]) and rsi15.iloc[-1] > rsi15.iloc[-4])
    v15 = ta.last_value(vr15) or 0.0
    comps = {
        "regime": REGIME_FIT[S].get(m.regime, 0.5),
        "structure": 0.30 * clip01(wick / 0.6) + 0.20 * (1.0 if reclaim else 0.0)
                     + 0.25 * (1.0 if hl_confirmed else 0.0)
                     + 0.25 * (1.0 if abs(lowk - s_ref) <= tol else 0.5),
        "momentum": 0.5 * (1.0 if broke_micro else 0.0) + 0.3 * (1.0 if hl_confirmed else 0.0) + 0.2 * (1.0 if rsi_rise else 0.0),
        "volume": 0.6 * clip01((best["vr"] - 1.0) / 3.0) + 0.4 * clip01(v15 / 1.5),
        "rel_strength": _rs_pos(rs.get("rs_1h"), -0.5, 2.5),
        "zone": clip01(1.0 - (entry - L) / (cfg.CAP_MAX_BOUNCE_ATR * a1)),
    }
    reasons = [
        f"Sharp selloff ({best['drop_atr']:.1f} ATR) into {s_name.replace('_', ' ')} with {best['vr']:.1f}x volume.",
        "Rejection of lows: " + ("long lower wick" if rej_wick else "") + (" + " if (rej_wick and reclaim) else "")
        + ("reclaimed broken support" if reclaim else ""),
        "No lower low since the climax candle.",
        "15M bullish confirmation: " + ("broke micro high" if broke_micro else "") + (" + " if (broke_micro and hl_confirmed) else "")
        + ("higher low above EMA20" if hl_confirmed else ""),
    ]
    return SetupResult(
        strategy=S, passed=True, reasons=reasons, entry=entry, invalidation=L,
        invalidation_text=f"Setup invalid if price closes/prints below the capitulation low {L:.6g}.",
        targets=targets, components=comps, candle_ts=str(m15.index[-1]), atr_1h=a1, atr_15m=a15,
        metrics={"drop_atr": best["drop_atr"], "climax_vol_ratio": best["vr"], "support": s_ref, "support_kind": s_name,
                 "wick_ratio": wick, "reclaim": reclaim, "broke_micro_high": broke_micro, "hl_confirmed": hl_confirmed,
                 "capitulation_low": L, "strict_mode": strict, **rs},
    )


# ======================================================================
# 2) Bear Market Relief Rally
# ======================================================================
def detect_relief(d: SymbolData, m: MarketState, cfg) -> SetupResult:
    S = RELIEF
    if m.regime != BEARISH:
        return _fail(S, "market_not_bearish")
    if m.btc_crash_active:
        return _fail(S, "btc_crash_active")
    h1, m15 = d.df1h, d.df15
    a1s, a15s, a1, a15 = _atrs(d)
    if not a1 or not a15:
        return _fail(S, "atr_unavailable")
    n = len(h1)
    win = int(cfg.RELIEF_LOW_WINDOW_1H)
    lows = h1["low"].iloc[-win:].to_numpy()
    pos = int(np.argmin(lows))
    li = n - win + pos
    bars_since = win - 1 - pos
    L = float(lows[pos])

    # ---- 2) توقف الهبوط + قاع محلي قابل للدفاع ----
    if bars_since < cfg.RELIEF_MIN_BARS_SINCE_LOW:
        return _fail(S, "downtrend_still_making_lows", bars_since_low=bars_since)
    idx1 = ta._utc_index(h1)
    post15 = m15[_post_mask(m15, idx1[li] + pd.Timedelta(hours=1))]
    if len(post15) and float(post15["low"].min()) < L - cfg.RELIEF_LOWER_LOW_TOL_ATR * a1:
        return _fail(S, "new_low_in_forming_candle")
    wick = ta.lower_wick_ratio(h1.iloc[li])
    lift = float(h1["low"].iloc[li + 1:].min()) - L if li + 1 < n else 0.0
    defended = bool(wick >= cfg.RELIEF_DEFENDED_WICK or lift >= cfg.RELIEF_DEFENDED_LIFT_ATR * a1)
    if not defended:
        return _fail(S, "local_low_not_defended", wick=wick)

    # ---- 3) تحسن الزخم على 1H ----
    rsi1 = ta.rsi(h1["close"], 14)
    r_now, r_prev = ta.last_value(rsi1), float(rsi1.iloc[-4]) if ta.finite(rsi1.iloc[-4]) else None
    if r_now is None or r_prev is None or r_now < cfg.RELIEF_RSI_MIN or r_now <= r_prev:
        return _fail(S, "no_momentum_improvement", rsi=r_now, rsi_prev=r_prev)

    # ---- 4) اختراق قمة محلية قصيرة على 15M بإغلاق ----
    last = m15.iloc[-1]
    lb = int(cfg.RELIEF_BREAKOUT_LOOKBACK_15M)
    hh = float(m15["high"].iloc[-1 - lb:-1].max())
    if not (ta.is_bullish(last) and last["close"] > hh):
        return _fail(S, "no_local_high_break", local_high=hh)

    # ---- 5) حجم مناسب ----
    v15 = ta.last_value(ta.vol_ratio(m15, 20)) or 0.0
    if v15 < cfg.RELIEF_MIN_VOL_RATIO_15M:
        return _fail(S, "weak_volume_on_breakout", vol_ratio=v15)

    entry = float(last["close"])
    if (entry - L) / a1 > cfg.RELIEF_MAX_BOUNCE_ATR:
        return _fail(S, "extended_from_low", bounce_atr=(entry - L) / a1)

    # ---- 6) مقاومات قريبة (أهداف أقرب): قمم 1H مؤكدة + EMA50 + أعلى قمة 24 ساعة ----
    lbk = int(cfg.RELIEF_RESISTANCE_LOOKBACK_1H)
    sub = h1.iloc[-lbk:]
    targets = []
    for p in ta.swing_highs(sub, 3, 3):
        px = float(sub["high"].iloc[p])
        if px > entry * 1.001:
            targets.append((px, "1h_swing_high"))
    e50 = float(ta.ema(h1["close"], 50).iloc[-1])
    if e50 > entry * 1.001:
        targets.append((e50, "1h_ema50"))
    h24 = float(h1["high"].iloc[-24:].max())
    if h24 > entry * 1.001:
        targets.append((h24, "24h_high"))
    if not targets:
        return _fail(S, "no_resistance_target_above")

    rs = ta.relative_strength(h1, d.btc_1h)
    comps = {
        "regime": REGIME_FIT[S].get(m.regime, 0.0),
        "structure": 0.4 * clip01(max(wick / 0.5, lift / (0.6 * a1))) + 0.3 * clip01(bars_since / 8.0)
                     + 0.3 * (1.0 if lift >= cfg.RELIEF_DEFENDED_LIFT_ATR * a1 else 0.0),
        "momentum": 0.5 * clip01((r_now - r_prev) / 10.0) + 0.5 * clip01((float(last["close"]) - hh) / (0.5 * a15)),
        "volume": clip01((v15 - 1.0) / 1.5),
        "rel_strength": _rs_pos(rs.get("rs_4h"), -1.0, 3.0),
        "zone": clip01(1.0 - (entry - L) / (cfg.RELIEF_MAX_BOUNCE_ATR * a1)),
    }
    reasons = [
        f"Market is BEARISH; selling paused: local low held for {bars_since} hourly candles.",
        f"1H momentum improving (RSI {r_prev:.0f} -> {r_now:.0f}).",
        "15M close broke the short-term local high (relief-rally trigger, not a trend reversal).",
        f"Volume {v15:.1f}x average on the breakout.",
    ]
    return SetupResult(
        strategy=S, passed=True, reasons=reasons, entry=entry, invalidation=L,
        invalidation_text=f"Setup invalid below the defended local low {L:.6g}. Counter-trend trade: take profits early.",
        targets=targets, components=comps, candle_ts=str(m15.index[-1]), atr_1h=a1, atr_15m=a15,
        metrics={"bars_since_low": bars_since, "local_low": L, "rsi": r_now, "vol_ratio_15m": v15, **rs},
    )


# ======================================================================
# 3) Relative Strength Breakout
# ======================================================================
def detect_rs_breakout(d: SymbolData, m: MarketState, cfg) -> SetupResult:
    S = RS_BREAKOUT
    if m.btc_crash_active:
        return _fail(S, "btc_crash_active")
    h1, m15 = d.df1h, d.df15
    a1s, a15s, a1, a15 = _atrs(d)
    if not a1 or not a15:
        return _fail(S, "atr_unavailable")

    # ---- 1+2) القوة النسبية مقابل BTC (1H/4H/24H) ----
    rs = ta.relative_strength(h1, d.btc_1h)
    r1, r4, r24 = rs.get("rs_1h"), rs.get("rs_4h"), rs.get("rs_24h")
    if not (ta.finite(r1) and ta.finite(r4) and ta.finite(r24)):
        return _fail(S, "rs_unavailable", **rs)
    if r24 < cfg.RS_MIN_24H or r4 < cfg.RS_MIN_4H or r1 < cfg.RS_MIN_1H:
        return _fail(S, "weak_vs_btc", **rs)

    # ---- 3+4+5) مقاومة واضحة + اختراق بإغلاق + حجم ----
    vr1 = ta.vol_ratio(h1, 20)
    n, base = len(h1), int(cfg.RS_BASE_LOOKBACK_1H)
    found = None
    for b in range(n - 1, n - 1 - int(cfg.RS_BREAK_RECENCY_1H), -1):
        if b - base < 0:
            continue
        w = h1.iloc[b - base:b]
        level = float(w["high"].max())
        ab = a1s.iloc[b]
        if not ta.finite(ab) or ab <= 0:
            continue
        cb = h1.iloc[b]
        if not cb["close"] > level + cfg.RS_BREAK_MIN_CLOSE_ATR * float(ab):
            continue
        touches = ta.count_touches(w["high"].to_numpy(), level, cfg.RS_RES_TOL_ATR * float(ab), 3)
        if touches < cfg.RS_MIN_RES_TOUCHES:
            continue
        v = vr1.iloc[b]
        if not ta.finite(v) or v < cfg.RS_MIN_VOL_RATIO:
            continue
        found = {"b": b, "level": level, "ab": float(ab), "touches": touches, "vr": float(v),
                 "cpos": ta.close_position(cb), "base_low": float(w["low"].min())}
        break
    if found is None:
        return _fail(S, "no_valid_breakout", **rs)
    b, level, ab = found["b"], found["level"], found["ab"]

    # ---- 6+7) إعادة اختبار وثبات المستوى ----
    idx1 = ta._utc_index(h1)
    t_after = idx1[b] + pd.Timedelta(hours=1)
    post15 = m15[_post_mask(m15, t_after)]
    post_lows = list(h1["low"].iloc[b + 1:]) + list(post15["low"])
    post_closes = list(h1["close"].iloc[b + 1:]) + list(post15["close"])
    if post_closes and min(post_closes) < level - cfg.RS_HOLD_TOL_ATR * ab:
        return _fail(S, "breakout_failed_back_inside", level=level)
    retested = bool(post_lows and min(post_lows) <= level + cfg.RS_RETEST_TOL_ATR * ab)

    last = m15.iloc[-1]
    entry = float(last["close"])
    if not (ta.is_bullish(last) and entry > level and entry > float(m15["close"].iloc[-2])):
        return _fail(S, "no_bullish_15m_confirmation", level=level)
    # ---- 8) لا مطاردة ----
    dist_atr = (entry - level) / ab
    max_chase = cfg.RS_MAX_CHASE_RETEST_ATR if retested else cfg.RS_MAX_CHASE_ATR
    if dist_atr > max_chase:
        return _fail(S, "extended_no_retest" if not retested else "extended_after_retest", dist_atr=dist_atr)

    inv = level
    if post_lows:
        inv = min(level, float(min(post_lows)))
    height = level - found["base_low"]
    targets = [(level + 1.0 * height, "measured_move_1.0"), (level + 1.618 * height, "measured_move_1.618")]
    if d.df4h is not None and len(d.df4h) >= 30:
        s4 = d.df4h.iloc[-100:]
        for p in ta.swing_highs(s4, 2, 2):
            px = float(s4["high"].iloc[p])
            if px > entry * 1.001:
                targets.append((px, "4h_swing_high"))

    e20, e50 = float(ta.ema(h1["close"], 20).iloc[-1]), float(ta.ema(h1["close"], 50).iloc[-1])
    c1 = float(h1["close"].iloc[-1])
    v15 = ta.last_value(ta.vol_ratio(m15, 20)) or 0.0
    comps = {
        "regime": REGIME_FIT[S].get(m.regime, 0.4),
        "structure": 0.4 * clip01(found["touches"] / 4.0) + 0.3 * (1.0 if retested else 0.4) + 0.3 * clip01(found["cpos"]),
        "momentum": (1.0 if (c1 > e20 > e50) else 0.5 if c1 > e50 else 0.0),
        "volume": 0.7 * clip01((found["vr"] - 1.0) / 2.0) + 0.3 * clip01(v15 / 1.5),
        "rel_strength": 0.5 * clip01(r24 / 6.0) + 0.3 * clip01(r4 / 3.0) + 0.2 * _rs_pos(r1, -0.5, 2.0),
        "zone": 1.0 if retested else 0.6 * clip01(1.0 - dist_atr / cfg.RS_MAX_CHASE_ATR),
    }
    reasons = [
        f"Outperforming BTC: +{r24:.1f}pp (24H), +{r4:.1f}pp (4H), {r1:+.1f}pp (1H).",
        f"1H close broke a resistance tested {found['touches']}x ({level:.6g}) on {found['vr']:.1f}x volume.",
        ("Retest held the level." if retested else "No retest yet, but price is still near the breakout level."),
        "15M bullish confirmation above the level.",
    ]
    return SetupResult(
        strategy=S, passed=True, reasons=reasons, entry=entry, invalidation=inv,
        invalidation_text=f"Setup invalid if price falls back below the breakout level {level:.6g} (retest low {inv:.6g}).",
        targets=targets, components=comps, candle_ts=str(m15.index[-1]), atr_1h=a1, atr_15m=a15,
        metrics={"breakout_level": level, "touches": found["touches"], "breakout_vol_ratio": found["vr"],
                 "retested": retested, "dist_atr": dist_atr, **rs},
    )


# ======================================================================
# 4) Volatility Range Rebound
# ======================================================================
def detect_range_rebound(d: SymbolData, m: MarketState, cfg) -> SetupResult:
    S = RANGE_REBOUND
    h1, m15 = d.df1h, d.df15
    a1s, a15s, a1, a15 = _atrs(d)
    if not a1 or not a15:
        return _fail(S, "atr_unavailable")
    win = int(cfg.RANGE_LOOKBACK_1H)
    w = h1.iloc[-(win + 2):-2]          # النطاق يُعرَّف قبل آخر شمعتين (كي لا يلوّثه الكسر الحالي)
    if len(w) < win:
        return _fail(S, "insufficient_range_history")
    hi, lo = float(w["high"].max()), float(w["low"].min())
    height = hi - lo
    hr = height / a1
    if not (cfg.RANGE_MIN_HEIGHT_ATR <= hr <= cfg.RANGE_MAX_HEIGHT_ATR):
        return _fail(S, "range_height_out_of_bounds", height_atr=hr)
    tol = cfg.RANGE_TOUCH_TOL_ATR * a1
    t_sup = ta.count_touches(w["low"].to_numpy(), lo, tol, 3)
    t_res = ta.count_touches(w["high"].to_numpy(), hi, tol, 3)
    if t_sup < cfg.RANGE_MIN_TOUCHES or t_res < cfg.RANGE_MIN_TOUCHES:
        return _fail(S, "range_not_validated", support_touches=t_sup, resistance_touches=t_res)
    er = ta.efficiency_ratio(h1["close"], win)
    if not ta.finite(er) or er > cfg.RANGE_MAX_ER:
        return _fail(S, "trending_not_range", er=er)

    # ---- لا دخول إذا كُسر الدعم بإغلاق واضح واستمر تحته ----
    brk = lo - cfg.RANGE_BREAK_TOL_ATR * a1
    if float(h1["close"].iloc[-1]) < brk or float(m15["close"].iloc[-1]) < brk:
        return _fail(S, "support_broken", support=lo)

    last = m15.iloc[-1]
    entry = float(last["close"])
    pos = (entry - lo) / height
    if pos > cfg.RANGE_ENTRY_ZONE:
        return _fail(S, "not_in_lower_range", position=pos)

    # ---- رفض سعري أو استعادة دعم ----
    recent1 = h1.iloc[-3:]
    recent15 = m15.iloc[-4:]
    dipped = bool((recent1["low"] < lo).any() or (recent15["low"] < lo).any())
    reclaimed = bool(dipped and entry > lo)
    wick_hit = False
    for df_ in (recent1, recent15):
        for _, r in df_.iterrows():
            if r["low"] <= lo + tol and r["close"] > lo and ta.lower_wick_ratio(r) >= 0.40:
                wick_hit = True
    if not (wick_hit or reclaimed):
        return _fail(S, "no_rejection_or_reclaim", position=pos)

    # ---- تأكيد الزخم والحجم ----
    rsi15 = ta.rsi(m15["close"], 14)
    rsi_rise = bool(ta.finite(rsi15.iloc[-1]) and ta.finite(rsi15.iloc[-3]) and rsi15.iloc[-1] > rsi15.iloc[-3])
    if not (ta.is_bullish(last) and entry > float(m15["close"].iloc[-2]) and rsi_rise):
        return _fail(S, "no_momentum_confirmation")
    vr15 = ta.vol_ratio(m15, 20)
    v15 = max(ta.last_value(vr15) or 0.0, float(vr15.iloc[-2]) if ta.finite(vr15.iloc[-2]) else 0.0)
    if v15 < cfg.RANGE_MIN_VOL_RATIO_15M:
        return _fail(S, "weak_volume", vol_ratio=v15)

    inv = min(lo, float(recent1["low"].min()), float(m15["low"].iloc[-6:].min()))
    mid = lo + height / 2.0
    top = hi - 0.2 * a1
    if mid <= entry:
        return _fail(S, "no_room_to_mid_range")
    targets = [(mid, "range_mid"), (top, "range_top")]

    rs = ta.relative_strength(h1, d.btc_1h)
    comps = {
        "regime": REGIME_FIT[S].get(m.regime, 0.3),
        "structure": 0.5 * clip01(t_sup / 4.0) + 0.3 * clip01(t_res / 3.0) + 0.2 * clip01(1.0 - er / cfg.RANGE_MAX_ER),
        "momentum": 0.5 * (1.0 if rsi_rise else 0.0) + 0.5 * (1.0 if reclaimed else 0.6),
        "volume": clip01(v15 / 1.5),
        "rel_strength": _rs_pos(rs.get("rs_4h"), -2.0, 4.0),
        "zone": clip01(1.0 - max(pos, 0.0) / cfg.RANGE_ENTRY_ZONE),
    }
    reasons = [
        f"Validated range {lo:.6g}-{hi:.6g} ({hr:.1f} ATR, {t_sup} support / {t_res} resistance touches).",
        "Price in the lower part of the range (no mid-range entries).",
        "Support rejection: " + ("reclaimed after a dip below support" if reclaimed else "long lower wick at support"),
        "15M momentum turning up with adequate volume.",
    ]
    return SetupResult(
        strategy=S, passed=True, reasons=reasons, entry=entry, invalidation=inv,
        invalidation_text=f"Setup invalid on a clear close below support {lo:.6g} that holds.",
        targets=targets, components=comps, candle_ts=str(m15.index[-1]), atr_1h=a1, atr_15m=a15,
        metrics={"range_low": lo, "range_high": hi, "position_in_range": pos, "support_touches": t_sup,
                 "resistance_touches": t_res, "er": er, **rs},
    )


DETECTORS = {
    CAPITULATION: detect_capitulation,
    RELIEF: detect_relief,
    RS_BREAKOUT: detect_rs_breakout,
    RANGE_REBOUND: detect_range_rebound,
}


def run_setup(strategy: str, data: SymbolData, market: MarketState, cfg) -> SetupResult:
    """تشغيل آمن: أي استثناء داخل استراتيجية يتحول إلى رفض مسجَّل ولا يوقف بقية الاستراتيجيات/العملات."""
    fn = DETECTORS.get(strategy)
    if fn is None:
        return _fail(strategy, "unknown_strategy")
    try:
        return fn(data, market, cfg)
    except Exception as e:   # noqa: BLE001
        log.exception(f"{data.symbol}: خطأ داخل {strategy}")
        return _fail(strategy, f"setup_error:{type(e).__name__}:{e}")
