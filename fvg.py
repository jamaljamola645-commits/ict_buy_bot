"""
fvg.py
======
الطبقة 7: Bullish FVG ناتج عن شمعة الـdisplacement.
"""

from __future__ import annotations
from config import Config


def has_bullish_imbalance(df_15m, displacement_idx: int) -> bool:
    """
    فحص هندسي بحت: هل توجد فجوة سعرية بين ذيل الشمعة السابقة للديسبليسمنت
    وذيل الشمعة التالية له؟ بصرف النظر تمامًا عن حجمها (ATR/%) أو طزاجتها
    لاحقًا -- هذا هو التعريف الأدنى لوجود "دليل اندفاع مؤسسي" وفق SMC، مستقل
    عن أي فلترة عملية إضافية (الحجم الأدنى اللازم لتصلح كمنطقة دخول مستقلة).
    مصدر وحيد للتعريف الهندسي -- تستخدمها find_fresh_fvg داخليًا، ويستوردها
    order_block.py مباشرة لتفادي ازدواج المنطق وخطر تعارضه لاحقًا.
    """
    n = len(df_15m)
    c3_idx = displacement_idx + 1
    c1_idx = displacement_idx - 1
    if c1_idx < 0 or c3_idx >= n:
        return False
    c1_high = float(df_15m["high"].iloc[c1_idx])
    c3_low = float(df_15m["low"].iloc[c3_idx])
    return c3_low > c1_high


def find_fresh_fvg(df_15m, displacement_idx: int, atr_val: float | None = None) -> dict | None:
    if not has_bullish_imbalance(df_15m, displacement_idx):
        return None

    c3_idx = displacement_idx + 1
    c1_idx = displacement_idx - 1
    c1_high = float(df_15m["high"].iloc[c1_idx])
    c3_low = float(df_15m["low"].iloc[c3_idx])

    fvg_low = c1_high
    fvg_high = c3_low
    if atr_val is not None and atr_val > 0:
        if (fvg_high - fvg_low) < Config.FVG_MIN_HEIGHT_ATR * atr_val:
            return None

    fvg_height_pct = ((fvg_high - fvg_low) / fvg_low) * 100
    if fvg_height_pct < Config.FVG_MIN_HEIGHT_PCT:
        return None

    fvg_mid = fvg_low + 0.5 * (fvg_high - fvg_low)
    n = len(df_15m)

    touched = False
    ce_tested = False
    fully_filled = False

    for i in range(c3_idx + 1, n):
        low_i = float(df_15m["low"].iloc[i])
        if low_i <= fvg_high:
            touched = True
        if low_i <= fvg_mid:
            ce_tested = True
        if low_i <= fvg_low:
            fully_filled = True
            break

    freshness_map = {"touched": touched, "ce_tested": ce_tested, "fully_filled": fully_filled}
    basis = getattr(Config, "FVG_FRESHNESS_BASIS", "fully_filled")
    fresh = not freshness_map.get(basis, fully_filled)

    return {
        "fvg_low": fvg_low,
        "fvg_high": fvg_high,
        "fvg_mid": fvg_mid,
        "formed_idx": c3_idx,
        "fresh": fresh,
        "touched": touched,
        "ce_tested": ce_tested,
        "fully_filled": fully_filled,
    }
