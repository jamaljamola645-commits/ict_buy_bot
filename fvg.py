"""
fvg.py
======
الطبقة 7: Bullish FVG ناتج عن شمعة الـdisplacement.

FVG = [Candle1.High, Candle3.Low] حيث Candle2 = شمعة الـdisplacement.
تم فصل حالات الاختبار (touched, ce_tested, fully_filled) لإتاحة مرونة في التقييم والاختبار.
"""

from __future__ import annotations
from config import Config      # في أعلى الملف، لا داخل الدالة

def find_fresh_fvg(df_15m, displacement_idx: int, atr_val: float | None = None) -> dict | None:
    n = len(df_15m)
    c3_idx = displacement_idx + 1
    c1_idx = displacement_idx - 1

    if c1_idx < 0 or c3_idx >= n:
        return None  # الشمعة الثالثة لم تتشكل بعد

    c1_high = float(df_15m["high"].iloc[c1_idx])
    c3_low = float(df_15m["low"].iloc[c3_idx])

    if c1_high >= c3_low:
        return None  # لا توجد فجوة فعلية

    fvg_low = c1_high
    fvg_high = c3_low
    if atr_val is not None and atr_val > 0:
        if (fvg_high - fvg_low) < Config.FVG_MIN_HEIGHT_ATR * atr_val:
            return None
            
    if c1_high >= c3_low:
       return None  # لا توجد فجوة صاعدة

    # --- فحص الحد الأدنى لارتفاع الفجوة بنسبة مئوية ---
    fvg_height_pct = ((fvg_high - fvg_low) / fvg_low) * 100
    if fvg_height_pct < Config.FVG_MIN_HEIGHT_PCT:
        return None  # استبعاد الفجوة لأن ارتفاعها أصغر من الحد المطلوب
    
    fvg_mid = fvg_low + 0.5 * (fvg_high - fvg_low)  # Consequent Encroachment (CE)

    # فحص حالات التفاعل والاختبار بعد تكون الشمعة الثالثة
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

    return {
        "fvg_low": fvg_low,
        "fvg_high": fvg_high,
        "fvg_mid": fvg_mid,
        "formed_idx": c3_idx,
        "fresh": not touched,  # تعتبر طازجة إذا لم يمسسها السعر بعد (untouched)
        "touched": touched,
        "ce_tested": ce_tested,
        "fully_filled": fully_filled,
    }
