"""
order_block.py
===============
منطقة دخول بديلة عن الـFVG: آخر شمعة هابطة (جسمها فقط) قبل شمعة الـDisplacement
مباشرة -- تمثل آخر ضغط بيع قبل الانعكاس الصاعد.

تُستخدم كبديل ثانٍ في سلسلة الأولوية (انظر entry_zones.py): FVG -> Order Block
-> OTE، فقط عندما لا تتشكل FVG صالحة/طازجة على نفس حدث الـSweep+Displacement.
"""

from __future__ import annotations
from config import Config


def find_order_block(df_15m, displacement_idx: int) -> dict | None:
    """
    يبحث للخلف من الشمعة السابقة مباشرة لـdisplacement_idx عن أقرب شمعة هابطة
    (Close < Open) ضمن نافذة قصيرة (OB_LOOKBACK شمعة). منطقة الـOrder Block =
    جسم تلك الشمعة (zone_low = الإغلاق، zone_high = الافتتاح لشمعة هابطة).
    """
    n = len(df_15m)
    lookback_start = max(0, displacement_idx - 1 - Config.OB_LOOKBACK)

    for i in range(displacement_idx - 1, lookback_start - 1, -1):
        if i < 0:
            break
        o = float(df_15m["open"].iloc[i])
        c = float(df_15m["close"].iloc[i])
        if c < o:  # شمعة هابطة
            zone_low = c
            zone_high = o

            # فحص الامتلاء (fresh): هل نزل أي سعر لاحق (بعد الـdisplacement)
            # إلى zone_low بالكامل -- نفس فلسفة فحص الامتلاء المستخدمة في fvg.py.
            filled = False
            for j in range(displacement_idx + 1, n):
                if float(df_15m["low"].iloc[j]) <= zone_low:
                    filled = True
                    break

            return {
                "zone_low": zone_low,
                "zone_high": zone_high,
                "fresh": not filled,
                "ob_idx": i,
            }
    return None

