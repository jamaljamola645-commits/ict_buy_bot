"""
breaker_block.py
==================
منطقة دخول بديلة: Breaker Block -- مع تحقق بنيوي من تحول القطبية (Polarity Flip).

البحث عن آخر شمعة هابطة (Bearish OB) عند الـ Swing Low والتي فشلت ودعمت الهبوط السابق،
ثم التأكد من اختراق السعر لأعلاها (zone_high) صعوداً بعد الـ Sweep/Reclaim لتأكيد
تحولها من مقاومة إلى دعم (Polarity Flip).
"""

from __future__ import annotations
from config import Config


def find_breaker_block(df_15m, sweep: dict, atr14) -> dict | None:
    """
    يبحث للخلف من swing_idx عن أقرب شمعة هابطة (c < o) ذات حجم وعزل مقبولين.
    يشترط تأكيد البنية (Structural Validation): يجب أن يكون السعر قد اخترق 
    أعلى الشمعة (zone_high) صعوداً بعد الـ Sweep/Reclaim لتتحول إلى Breaker صالح.
    """
    swing_idx = sweep["swing_idx"]
    sweep_idx = sweep["sweep_idx"]
    reclaim_idx = sweep.get("reclaim_idx", sweep_idx)
    n = len(df_15m)
    lookback_start = max(0, swing_idx - Config.BREAKER_LOOKBACK)

    for i in range(swing_idx, lookback_start - 1, -1):
        o = float(df_15m["open"].iloc[i])
        c = float(df_15m["close"].iloc[i])
        if c >= o:  # ليست شمعة هابطة (نحتفظ بالشمعة الهابطة كتعريف كلاسيكي)
            continue

        atr_val = float(atr14.iloc[i]) if atr14.iloc[i] == atr14.iloc[i] else None
        if not atr_val or atr_val <= 0:
            continue

        body_atr_ratio = (o - c) / atr_val
        if body_atr_ratio < Config.BREAKER_MIN_BODY_ATR:
            continue  # جسم ضئيل جداً

        # فحص العزل المحلي
        iso_start = max(0, i - Config.BREAKER_ISOLATION_WINDOW)
        if i > iso_start:
            prior_low = float(df_15m["low"].iloc[iso_start:i].min())
            if float(df_15m["low"].iloc[i]) > prior_low:
                continue

        zone_low = c   # الإغلاق للشمعة الهابطة
        zone_high = o  # الافتتاح للشمعة الهابطة
        breaker_low = float(df_15m["low"].iloc[i])

        # --- 1. التحقق البنيوي (Structural Validation / Polarity Flip) ---
        # يجب أن ينكسر zone_high إلى الأعلى بإغلاق بعد شمعة الـ Reclaim
        broken_above = False
        break_idx = -1
        for k in range(reclaim_idx + 1, n):
            if float(df_15m["close"].iloc[k]) > zone_high:
                broken_above = True
                break_idx = k
                break

        if not broken_above:
            continue  # المنطقة لم تُخترق صعوداً بعد، بالتالي لم تصبح Breaker فعالاً

        # --- 2. فحص حالات الاختبار والامتلاء (Mitigation / Freshness) بعد الاختراق ---
        touched = False
        fully_filled = False
        midpoint = zone_low + 0.5 * (zone_high - zone_low)
        mid_tested = False

        for j in range(break_idx + 1, n):
            j_low = float(df_15m["low"].iloc[j])
            if j_low <= zone_high:
                touched = True
            if j_low <= midpoint:
                mid_tested = True
            if j_low <= zone_low:
                fully_filled = True
                break

        return {
            "zone_low": zone_low,
            "zone_high": zone_high,
            "breaker_low": breaker_low,
            "fresh": not touched,  # المنطقة العذراء هي التي لم يمسسها السعر بعد الاختراق
            "touched": touched,
            "mid_tested": mid_tested,
            "fully_filled": fully_filled,
            "breaker_idx": i,
            "break_idx": break_idx,
        }

    return None
