"""
order_block.py
===============
منطقة دخول بديلة عن الـFVG: آخر شمعة هابطة (جسمها فقط) قبل شمعة الـDisplacement
مباشرة -- تمثل آخر ضغط بيع قبل الانعكاس الصاعد.

تعديل جوهري بعد حادثة BCH: لم يعد الـOB صالحًا أبدًا إن لم تتشكّل فجوة سعرية
هندسيًا (حتى لو لم تعد "طازجة" الآن) أثناء نفس حركة الديسبليسمنت -- غياب أي
فجوة يعني عدم وجود دليل على اندفاع مؤسسي حقيقي، لا مجرد شمعة هابطة عادية
تلتها شمعة صاعدة. يُضبط عبر Config.OB_REQUIRE_FVG_CONFLUENCE (افتراضيًا True).
"""

from __future__ import annotations
from config import Config
from fvg import has_bullish_imbalance

def find_order_block(df_15m, sweep: dict, displacement_idx: int, atr14) -> dict | None:
    n = len(df_15m)
    sweep_idx = sweep.get("sweep_idx", 0) if isinstance(sweep, dict) else 0

    # جديد: التحقق من وجود فجوة سعرية هندسيًا (بصرف النظر عن طزاجتها الآن) قبل
    # أي بحث عن شمعة OB -- إن لم تتشكّل، لا يوجد OB صالح لهذا الحدث إطلاقًا
    # (حادثة BCH: اندفاع بلا أي فجوة = لا دليل على عدم توازن مؤسسي حقيقي).
    # تصحيح: فحص هندسي بحت بلا أي فلتر حجم -- فجوة صغيرة جدًا لا تزال دليلًا
    # كافيًا على اندفاع مؤسسي، ولا يجب رفض الـOB بسببها فقط لأنها "صغيرة"
    if getattr(Config, "OB_REQUIRE_FVG_CONFLUENCE", True):
        try:
            atr_disp = atr14.iloc[displacement_idx]
            atr_at_disp = float(atr_disp) if atr_disp == atr_disp else None
        except Exception:
            atr_at_disp = None
        if not has_bullish_imbalance(df_15m, displacement_idx, atr_val=atr_at_disp):
            return None

    lookback_start = max(sweep_idx + 1, displacement_idx - 1 - Config.OB_LOOKBACK)

    for i in range(displacement_idx - 1, lookback_start - 1, -1):
        o = float(df_15m["open"].iloc[i])
        c = float(df_15m["close"].iloc[i])
        if c >= o:
            continue

        atr_val = float(atr14.iloc[i]) if atr14.iloc[i] == atr14.iloc[i] else None
        if not atr_val or atr_val <= 0:
            continue

        body_atr_ratio = (o - c) / atr_val
        if body_atr_ratio < Config.OB_MIN_BODY_ATR:
            continue

        iso_start = max(sweep_idx + 1, i - Config.OB_ISOLATION_WINDOW)
        if i > iso_start:
            prior_low = float(df_15m["low"].iloc[iso_start:i].min())
            if float(df_15m["low"].iloc[i]) > prior_low:
                continue

        zone_low = c
        zone_high = o
        ob_low = float(df_15m["low"].iloc[i])
        ob_mid = zone_low + 0.5 * (zone_high - zone_low)

        touched = False
        ce_tested = False
        fully_filled = False

        for j in range(displacement_idx + 1, n):
            j_low = float(df_15m["low"].iloc[j])
            if j_low <= zone_high:
                touched = True
            if j_low <= ob_mid:
                ce_tested = True
            if j_low <= ob_low:
                fully_filled = True
                break

        freshness_map = {"touched": touched, "ce_tested": ce_tested, "fully_filled": fully_filled}
        basis = getattr(Config, "FVG_FRESHNESS_BASIS", "fully_filled")
        fresh = not freshness_map.get(basis, fully_filled)

        return {
            "zone_low": zone_low,
            "zone_high": zone_high,
            "ob_low": ob_low,
            "fresh": fresh,
            "touched": touched,
            "ce_tested": ce_tested,
            "fully_filled": fully_filled,
            "has_fvg_confluence": True,   # ثابتة True هنا لأننا لم نكن لنصل هذا السطر لولا ذلك
            "ob_idx": i,
        }
    return None
