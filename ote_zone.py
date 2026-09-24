"""
ote_zone.py
===========
منطقة دخول بديلة (fallback هندسي أخير): Optimal Trade Entry -- نطاق فيبوناتشي
61.8%-79% من الساق الصاعدة الكاملة (من قاع الـSweep إلى قمة شمعة الـDisplacement).

تم تفصيل مستويات فيبوناتشي (61.8%, 70.5%, 79%) وفصل حالات التفاعل والاختبار.
"""

from __future__ import annotations
from config import Config


def find_ote_zone(df_15m, sweep: dict, displacement: dict) -> dict | None:
    leg_low = float(sweep["sweep_low"])
    disp_idx = displacement["displacement_idx"]
    leg_high = float(df_15m["high"].iloc[disp_idx])
    leg_range = leg_high - leg_low

    if leg_range <= 0:
        return None

    shallow_ratio = getattr(Config, "OTE_FIB_SHALLOW", 0.618)
    deep_ratio = getattr(Config, "OTE_FIB_DEEP", 0.790)
    sweet_spot_ratio = 0.705

    zone_high = leg_high - shallow_ratio * leg_range  # مستوى 61.8%
    zone_low = leg_high - deep_ratio * leg_range      # مستوى 79.0%
    ote_mid = leg_high - sweet_spot_ratio * leg_range   # مستوى 70.5% (Sweet Spot)

    n = len(df_15m)
    touched = False
    mid_tested = False
    fully_filled = False

    for j in range(disp_idx + 1, n):
        j_low = float(df_15m["low"].iloc[j])
        if j_low <= zone_high:
            touched = True
        if j_low <= ote_mid:
            mid_tested = True
        if j_low <= zone_low:
            fully_filled = True
            break

    return {
        "zone_low": zone_low,
        "zone_high": zone_high,
        "ote_mid": ote_mid,
        "fresh": not touched,  # طازجة = لم يمسسها السعر بعد (untouched)
        "touched": touched,
        "mid_tested": mid_tested,
        "fully_filled": fully_filled,
        "leg_low": leg_low,
        "leg_high": leg_high,
    }
