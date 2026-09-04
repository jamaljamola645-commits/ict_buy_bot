"""
breaker_block.py
==================
منطقة دخول بديلة أخرى: Breaker Block -- تفسير مبسّط وقابل للتنفيذ ضمن نفس
نافذة البيانات المُستخدمة لبقية مناطق الدخول (بدون تتبع حالة إضافية عبر
الدورات، خلافًا للتعريف الكلاسيكي الأعقد الذي يتطلب رصد فشل Order Block
واختراقه ثم إعادة اختباره كحدثين منفصلين زمنيًا).

التفسير المُعتمد هنا: آخر شمعة هابطة ضمن الساق النازلة التي أدت إلى تكوّن
الـSwing Low نفسه (البحث للخلف من swing_idx، وليس من displacement_idx كما في
Order Block) -- تمثل "الدعم الذي فشل" قبل أن يُكتسح بالكامل عبر الـSweep. بعد
الانعكاس (Sweep+Displacement مؤكَّدان)، يتحوّل جسم تلك الشمعة إلى منطقة
Breaker تُستخدم كدعم عند إعادة اختبارها.

الفارق عن Order Block: الأخير يبحث للخلف من شمعة الـDisplacement (آخر ضغط بيع
مباشر قبل الانعكاس)، بينما الـBreaker يبحث للخلف من الـSwing Low نفسه (الساق
التي أدت لتكوّن القاع الذي اكتُسح لاحقًا) -- عادة منطقتان مختلفتان هندسيًا.
"""

from __future__ import annotations
from config import Config


def find_breaker_block(df_15m, sweep: dict) -> dict | None:
    """
    يبحث للخلف من swing_idx (شاملًا) عن أقرب شمعة هابطة (Close < Open) ضمن
    نافذة قصيرة (BREAKER_LOOKBACK شمعة). منطقة الـBreaker = جسم تلك الشمعة.
    """
    swing_idx = sweep["swing_idx"]
    sweep_idx = sweep["sweep_idx"]
    n = len(df_15m)
    lookback_start = max(0, swing_idx - Config.BREAKER_LOOKBACK)

    for i in range(swing_idx, lookback_start - 1, -1):
        if i < 0:
            break
        o = float(df_15m["open"].iloc[i])
        c = float(df_15m["close"].iloc[i])
        if c < o:  # شمعة هابطة
            zone_low = c
            zone_high = o

            # فحص الامتلاء (fresh): هل نزل أي سعر لاحق (بعد الـsweep) إلى
            # zone_low بالكامل -- نفس فلسفة الفحص المستخدمة في fvg.py/order_block.py.
            filled = False
            for j in range(sweep_idx + 1, n):
                if float(df_15m["low"].iloc[j]) <= zone_low:
                    filled = True
                    break

            return {
                "zone_low": zone_low,
                "zone_high": zone_high,
                "fresh": not filled,
                "breaker_idx": i,
            }
    return None
