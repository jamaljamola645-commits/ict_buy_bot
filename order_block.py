"""
order_block.py
===============
منطقة دخول بديلة عن الـFVG: آخر شمعة هابطة (جسمها فقط) قبل شمعة الـDisplacement
مباشرة -- تمثل آخر ضغط بيع قبل الانعكاس الصاعد.

تُستخدم كبديل ثانٍ في سلسلة الأولوية (انظر entry_zones.py): FVG -> Order Block -> OTE.
تم إضافة ob_low كمرجع أمان لوقف الخسارة (SL Reference)، وتفصيل حالات التفاعل والامتلاء.
"""

from __future__ import annotations
from config import Config


def find_order_block(df_15m, displacement_idx: int, atr14) -> dict | None:
    """
    يبحث للخلف من الشمعة السابقة مباشرة لـdisplacement_idx عن أقرب شمعة هابطة
    (Close < Open) ضمن نافذة قصيرة (OB_LOOKBACK شمعة). منطقة الـOrder Block =
    جسم تلك الشمعة (zone_low = الإغلاق، zone_high = الافتتاح لشمعة هابطة).
    """
    n = len(df_15m)
    lookback_start = max(0, displacement_idx - 1 - Config.OB_LOOKBACK)

    for i in range(displacement_idx - 1, lookback_start - 1, -1):
        o = float(df_15m["open"].iloc[i])
        c = float(df_15m["close"].iloc[i])
        if c >= o:  # ليست شمعة هابطة
            continue

        # فلتر الحجم (بروز الشمعة الهابطة)
        atr_val = float(atr14.iloc[i]) if atr14.iloc[i] == atr14.iloc[i] else None
        if not atr_val or atr_val <= 0:
            continue

        body_atr_ratio = (o - c) / atr_val
        if body_atr_ratio < Config.OB_MIN_BODY_ATR:
            continue  # جسم ضئيل جداً، لا يُعتبر ضغط بيع مميزاً

        # فحص العزل المحلي
        iso_start = max(0, i - Config.OB_ISOLATION_WINDOW)
        if i > iso_start:
            prior_low = float(df_15m["low"].iloc[iso_start:i].min())
            if float(df_15m["low"].iloc[i]) > prior_low:
                continue  # ليست قاعًا محليًا جديدًا

        zone_low = c   # الإغلاق للشمعة الهابطة (جسم الشمعة)
        zone_high = o  # الافتتاح للشمعة الهابطة
        ob_low = float(df_15m["low"].iloc[i])  # الذيل السفلي لاستخدامه كمرجع للستوب (SL Reference)
        ob_mid = zone_low + 0.5 * (zone_high - zone_low)

        # فحص حالات التفاعل والاختبار (Mitigation Breakdown)
        touched = False
        mid_tested = False
        fully_filled = False

        for j in range(displacement_idx + 1, n):
            j_low = float(df_15m["low"].iloc[j])
            if j_low <= zone_high:
                touched = True
            if j_low <= ob_mid:
                mid_tested = True
            if j_low <= zone_low:
                fully_filled = True
                break

        return {
            "zone_low": zone_low,
            "zone_high": zone_high,
            "ob_low": ob_low,  # مرجع حساب Stop Loss
            "fresh": not touched,  # طازجة = لم تُختبر بعد (untouched)
            "touched": touched,
            "mid_tested": mid_tested,
            "fully_filled": fully_filled,
            "ob_idx": i,
        }
    return None
