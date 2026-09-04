"""
entry_zones.py
===============
يُطبِّق سلسلة أولوية منطقة الدخول بعد كل Sweep+Displacement صالح:

    FVG (الأفضل عادة)  ->  Order Block  ->  OTE (fallback هندسي أخير)

أول منطقة صالحة وطازجة (fresh) تُستخدم؛ لا نفتح أكثر من صفقة/pending setup على
نفس الحدث. هذا يُوسِّع تغطية الفرص (لا نفوّت sweep+displacement صحيحين لمجرد
عدم تشكّل فجوة سعرية) دون تعدد صفقات متضاربة على نفس الحركة.

الشكل الموحَّد لكل منطقة (بغض النظر عن نوعها):
    {"type": "FVG"|"OB"|"OTE", "zone_low": float, "zone_high": float,
     "fresh": bool, "detail": dict}   # detail = القاموس الأصلي الخاص بنوعها
"""

from __future__ import annotations
from fvg import find_fresh_fvg
from order_block import find_order_block
from ote_zone import find_ote_zone


def find_entry_zone(df_15m, sweep: dict, displacement: dict, atr14) -> dict | None:
    fvg = find_fresh_fvg(df_15m, displacement["displacement_idx"])
    if fvg and fvg.get("fresh"):
        return {
            "type": "FVG",
            "zone_low": fvg["fvg_low"],
            "zone_high": fvg["fvg_high"],
            "fresh": True,
            "detail": fvg,
        }

    ob = find_order_block(df_15m, displacement["displacement_idx"], atr14)
    if ob and ob.get("fresh"):
        return {
            "type": "OB",
            "zone_low": ob["zone_low"],
            "zone_high": ob["zone_high"],
            "fresh": True,
            "detail": ob,
        }

    breaker = find_breaker_block(df_15m, sweep)
    if breaker and breaker.get("fresh"):
        return {
            "type": "BREAKER",
            "zone_low": breaker["zone_low"],
            "zone_high": breaker["zone_high"],
            "fresh": True,
            "detail": breaker,
        }

    ote = find_ote_zone(df_15m, sweep, displacement)
    if ote and ote.get("fresh"):
        return {
            "type": "OTE",
            "zone_low": ote["zone_low"],
            "zone_high": ote["zone_high"],
            "fresh": True,
            "detail": ote,
        }

    return None
