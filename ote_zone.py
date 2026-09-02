"""
ote_zone.py
===========
منطقة دخول بديلة (fallback هندسي أخير): Optimal Trade Entry -- نطاق فيبوناتشي
61.8%-79% من الساق الصاعدة الكاملة (من قاع الـSweep إلى قمة شمعة الـDisplacement).

مستقلة هندسيًا عن وجود FVG أو Order Block -- تُغطي حالات كثيرة يحدث فيها
Sweep+Displacement صحيحان دون أن تتشكل فجوة سعرية أو Order Block واضح، فلا
تضيع الفرصة بالكامل كما كان يحدث سابقًا عند الاعتماد على FVG فقط.
"""

from __future__ import annotations
from config import Config


def find_ote_zone(df_15m, sweep: dict, displacement: dict) -> dict | None:
    leg_low = float(sweep["sweep_low"])
    leg_high = float(df_15m["high"].iloc[displacement["displacement_idx"]])
    leg_range = leg_high - leg_low

    if leg_range <= 0:
        return None

    zone_high = leg_high - Config.OTE_FIB_SHALLOW * leg_range  # مستوى 61.8%
    zone_low = leg_high - Config.OTE_FIB_DEEP * leg_range      # مستوى 79%

    return {
        "zone_low": zone_low,
        "zone_high": zone_high,
        "fresh": True,  # لا يوجد مفهوم "امتلاء" لمنطقة فيبوناتشي هندسية بحتة
        "leg_low": leg_low,
        "leg_high": leg_high,
    }
