"""
ote_zone.py
===========
منطقة دخول بديلة (fallback هندسي أخير): Optimal Trade Entry -- نطاق فيبوناتشي
61.8%-79% من الساق الصاعدة الكاملة (من قاع الـSweep إلى قمة شمعة الـDisplacement).

مستقلة هندسيًا عن وجود FVG أو Order Block -- تُغطي حالات كثيرة يحدث فيها
Sweep+Displacement صحيحان دون أن تتشكل فجوة سعرية أو Order Block واضح، فلا
تضيع الفرصة بالكامل كما كان يحدث سابقًا عند الاعتماد على FVG فقط.

**تم إضافة فحص الامتلاء (Freshness) بنفس منطق FVG/OB، لمنع قبول ارتدادات
قديمة/منتهية الصلاحية.**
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

    zone_high = leg_high - Config.OTE_FIB_SHALLOW * leg_range  # 61.8%
    zone_low = leg_high - Config.OTE_FIB_DEEP * leg_range      # 79%

    # فحص الامتلاء: بنفس منطق fvg.py/order_block.py
    # هل نزل أي low لاحق (بعد شمعة الـDisplacement) إلى داخل/تحت zone_low؟
    n = len(df_15m)
    filled = False
    for j in range(disp_idx + 1, n):
        if float(df_15m["low"].iloc[j]) <= zone_low:
            filled = True
            break

    return {
        "zone_low": zone_low,
        "zone_high": zone_high,
        "fresh": not filled,
        "leg_low": leg_low,
        "leg_high": leg_high,
    }
