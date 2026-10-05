"""
entry_zones.py
===============
يُطبِّق سلسلة أولوية منطقة الدخول بعد كل Sweep+Displacement صالح:

    FVG (الأفضل عادة) -> Order Block -> Breaker Block -> OTE (fallback هندسي أخير)

أول منطقة صالحة وطازجة (fresh) تُستخدم؛ لا نفتح أكثر من صفقة/pending setup على
نفس الحدث.

الشكل الموحَّد لكل منطقة (بغض النظر عن نوعها):
    {"type": "FVG"|"OB"|"BREAKER"|"OTE", "zone_low": float, "zone_high": float,
     "fresh": bool, "detail": dict}
"""

from __future__ import annotations
from fvg import find_fresh_fvg
from order_block import find_order_block
from breaker_block import find_breaker_block
from ote_zone import find_ote_zone

import logging
log = logging.getLogger("ICT-Buy-Bot.entry_zones")

def find_entry_zone(df_15m, sweep: dict, displacement: dict, atr14) -> dict | None:
    """
    تقييم مناطق الدخول المتاحة حسب الأولوية المحددة واسترجاع أول منطقة طازجة (fresh).
    يضمن تمرير البيانات والتفاصيل البنيوية الجديدة بالكامل داخل القاموس detail.
    """
    # 1. Fair Value Gap (FVG)
    fvg = find_fresh_fvg(
        df_15m, displacement["displacement_idx"],
        atr_val=float(atr14.iloc[int(displacement["displacement_idx"])]),
    )
    if fvg and fvg.get("fresh"):
        return {
            "type": "FVG",
            "zone_low": fvg["fvg_low"],
            "zone_high": fvg["fvg_high"],
            "fresh": True,
            "detail": fvg,
        }

    # 2. Order Block (OB)
    ob = find_order_block(df_15m, sweep, displacement["displacement_idx"], atr14)
    if ob and ob.get("fresh"):
        return {
            "type": "OB",
            "zone_low": ob["zone_low"],
            "zone_high": ob["zone_high"],
            "ob_low": ob["ob_low"],
            "fresh": True,
            "detail": ob,
        }

    # 3. Breaker Block
    breaker = find_breaker_block(df_15m, sweep, atr14)
    if breaker and breaker.get("fresh"):
        return {
            "type": "BREAKER",
            "zone_low": breaker["zone_low"],
            "zone_high": breaker["zone_high"],
            "fresh": True,
            "detail": breaker,
        }

    # 4. Optimal Trade Entry (OTE)
    ote = find_ote_zone(
        df_15m, sweep, displacement,
        confluence_zones=[("FVG", fvg), ("OB", ob), ("BREAKER", breaker)],
        atr14=atr14,
    )
    if ote and not ote.get("touched") and not ote.get("has_confluence") and not ote.get("fresh"):
        log.debug("OTE rejected: no confluence")   
        
    if ote and ote.get("fresh"):
        return {
            "type": "OTE",
            "zone_low": ote["zone_low"],
            "zone_high": ote["zone_high"],
            "fresh": True,
            "detail": ote,
        }

    return None
