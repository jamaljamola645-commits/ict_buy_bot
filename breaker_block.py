"""
breaker_block.py
==================
Bullish Breaker Block وفق التسلسل البنيوي:
    L1 (swing low) -> H1 (قمة مؤقتة) -> Sweep تحت L1 (LL) -> Displacement يغلق فوق H1

شمعة البريكر = آخر شمعة صاعدة عند H1 (بين L1 و LL).
الكسر = إغلاق جسم فوق High شمعة البريكر وفوق H1، بشمعة اندفاعية، مع FVG قريب.
"""

from __future__ import annotations
from config import Config
from fvg import has_bullish_imbalance


def find_breaker_block(df_15m, sweep: dict, atr14) -> dict | None:
    if sweep.get("swing_idx") is None:      # Sweep على مستوى فريم أكبر (key_levels): لا L1/H1 على 15M
        return None
    swing_idx = int(sweep["swing_idx"])
    sweep_idx = int(sweep["sweep_idx"])
    reclaim_idx = int(sweep.get("reclaim_idx", sweep_idx))
    reclaim_idx = max(reclaim_idx, sweep_idx)
    n = len(df_15m)

    # يجب وجود شمعة واحدة على الأقل بين L1 والـ Sweep لتشكيل H1
    if sweep_idx - swing_idx < 2 or sweep_idx >= n:
        return None

    opens = df_15m["open"].to_numpy(dtype=float)
    highs = df_15m["high"].to_numpy(dtype=float)
    lows = df_15m["low"].to_numpy(dtype=float)
    closes = df_15m["close"].to_numpy(dtype=float)

    # ── 1) سحب السيولة: LL < L1 ──────────────────────────────────────────
    l1_low = lows[swing_idx]
    ll_low = float(lows[sweep_idx:reclaim_idx + 1].min())
    if not (ll_low < l1_low):
        return None

    # ── 2) القمة المؤقتة H1 (بين L1 والـ Sweep) ──────────────────────────
    h1_idx = max(range(swing_idx + 1, sweep_idx), key=lambda x: (highs[x], x))
    h1_high = float(highs[h1_idx])

    # ── 3) شمعة البريكر: آخر شمعة صاعدة عند H1 ───────────────────────────
    backtrack = int(getattr(Config, "BREAKER_H1_BACKTRACK", 5))
    lo_bound = max(swing_idx + 1, h1_idx - backtrack)
    breaker_idx = None
    for i in range(h1_idx, lo_bound - 1, -1):
        if closes[i] > opens[i]:
            breaker_idx = i
            break
    if breaker_idx is None:
        return None

    breaker_high = float(highs[breaker_idx])
    breaker_low = float(lows[breaker_idx])
    zone_high = breaker_high
    low_mode = getattr(Config, "BREAKER_ZONE_LOW_MODE", "low")  # "low" | "close"
    zone_low = float(closes[breaker_idx]) if low_mode == "close" else breaker_low
    if not (zone_high > zone_low):
        return None

    # ── 4) الكسر الصريح بإغلاق الجسم فوق High البريكر وفوق H1 ────────────
    trigger = max(breaker_high, h1_high)
    max_bars = int(getattr(Config, "BREAKER_MAX_BARS_TO_BREAK", 40))
    start = sweep_idx + 1
    end = min(n, start + max_bars)

    break_idx = -1
    for k in range(start, end):
        if closes[k] < ll_low:          # انهيار الهيكل: الـ Sweep فشل
            return None
        if closes[k] > trigger:
            break_idx = k
            break
    if break_idx < 0:
        return None

    # ── 5) شمعة الكسر اندفاعية (Displacement) ────────────────────────────
    try:
        atr_b = atr14.iloc[break_idx]
        atr_at_break = float(atr_b) if atr_b == atr_b else None
    except Exception:
        atr_at_break = None

    min_body = float(getattr(Config, "BREAKER_BREAK_MIN_BODY_ATR", 0.6))
    if min_body > 0:
        if not atr_at_break or atr_at_break <= 0:
            return None
        if (closes[break_idx] - opens[break_idx]) / atr_at_break < min_body:
            return None

    # ── 6) FVG مصاحب ومتداخل/قريب من المنطقة ─────────────────────────────
    fvg_low = fvg_high = None
    if getattr(Config, "BREAKER_REQUIRE_FVG_CONFLUENCE", True):
        if not has_bullish_imbalance(df_15m, break_idx, atr_val=atr_at_break):
            return None
        fvg_low = float(highs[break_idx - 1])
        fvg_high = float(lows[break_idx + 1])
        dist_atr = float(getattr(Config, "BREAKER_FVG_MAX_DIST_ATR", 1.0))
        tol = dist_atr * atr_at_break if atr_at_break else 0.0
        if not (fvg_low <= zone_high + tol and fvg_high >= zone_low - tol):
            return None

    # ── 7) الـ Freshness (تبدأ بعد شمعة c3 الخاصة بالـ FVG) ───────────────
    touched = ce_tested = fully_filled = False
    midpoint = zone_low + 0.5 * (zone_high - zone_low)
    for j in range(break_idx + 2, n):
        j_low = float(lows[j])
        if j_low <= zone_high:
            touched = True
        if j_low <= midpoint:
            ce_tested = True
        if j_low <= zone_low:
            fully_filled = True
            break

    freshness_map = {"touched": touched, "ce_tested": ce_tested, "fully_filled": fully_filled}
    basis = getattr(Config, "FVG_FRESHNESS_BASIS", "fully_filled")
    fresh = not freshness_map.get(basis, fully_filled)

    return {
        "zone_low": zone_low,
        "zone_high": zone_high,
        "breaker_low": breaker_low,
        "fresh": fresh,
        "touched": touched,
        "ce_tested": ce_tested,
        "fully_filled": fully_filled,
        "breaker_idx": breaker_idx,
        "break_idx": break_idx,
        # مفاتيح إضافية (لا تؤثر على الكود الحالي)
        "h1_idx": h1_idx,
        "fvg_low": fvg_low,
        "fvg_high": fvg_high,
    }
