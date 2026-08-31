"""
fvg.py
======
الطبقة 7: Fresh Bullish FVG ناتج عن نفس شمعة الـdisplacement.

FVG = [Candle1.High, Candle3.Low] حيث Candle2 = شمعة الـdisplacement.
"Fresh" يعني لم تُملأ (لم يعد السعر ليغلق/ينزل تحت حافتها السفلى بالكامل) منذ تكوّنها.
ملاحظة: يتطلب اكتشاف الـFVG اكتمال الشمعة الثالثة (بعد الـdisplacement بشمعة واحدة).
"""

from __future__ import annotations


def find_fresh_fvg(df_15m, displacement_idx: int) -> dict | None:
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

    # فحص الامتلاء: هل نزل أي low لاحق إلى فوق أو داخل حافة الـFVG السفلى بالكامل (ملء تام)؟
    filled = False
    for i in range(c3_idx + 1, n):
        if float(df_15m["low"].iloc[i]) <= fvg_low:
            filled = True
            break

    return {
        "fvg_low": fvg_low,
        "fvg_high": fvg_high,
        "formed_idx": c3_idx,
        "fresh": not filled,
    }
