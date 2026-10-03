"""
order_block.py
===============
منطقة دخول بديلة عن الـFVG: آخر شمعة هابطة (جسمها فقط) قبل شمعة الـDisplacement
مباشرة -- تمثل آخر ضغط بيع قبل الانعكاس الصاعد.

تُستخدم كبديل ثانٍ في سلسلة الأولوية (انظر entry_zones.py): FVG -> Order Block -> Breaker -> OTE.

تعديلات هذه النسخة:
- البحث عن شمعة الـOB لا يتجاوز الآن sweep_idx للخلف -- يضمن ارتباط الـOB
  فعليًا بحدث سحب السيولة نفسه، لا بشمعة هابطة من سياق سابق غير مرتبط.
- fully_filled (الإبطال الحقيقي) يعتمد الآن على ob_low (الذيل) بدل zone_low
  (الجسم) -- وصول السعر لجسم الشمعة فقط لم يعد يُسقط المنطقة قبل أوانها.
- fresh يعتمد على Config.FVG_FRESHNESS_BASIS (نفس آلية fvg.py) بدل touched
  دائمًا -- لمس أولي (حتى لو كان الارتداد الحي نفسه) لم يعد يُسقط الطزاجة.
- has_fvg_confluence: علامة جودة إضافية (بيانات فقط، ليست بوابة رفض) تُشير هل
  تشكّلت فجوة سعرية فعلية مصاحبة لنفس حركة الديسبليسمنت -- متاحة لاستخدامها
  لاحقًا في scoring.py إن رغبتِ، دون كسر سلسلة الأولوية الحالية.
"""

from __future__ import annotations
from config import Config
from fvg import find_fresh_fvg


def find_order_block(df_15m, sweep: dict, displacement_idx: int, atr14) -> dict | None:
    """
    يبحث للخلف من الشمعة السابقة مباشرة لـdisplacement_idx عن أقرب شمعة هابطة
    (Close < Open)، محدودًا بين sweep_idx وOB_LOOKBACK (أيهما يحصر النطاق أكثر).
    """
    n = len(df_15m)
    sweep_idx = sweep.get("sweep_idx", 0) if isinstance(sweep, dict) else 0

    lookback_start = max(sweep_idx, displacement_idx - 1 - Config.OB_LOOKBACK)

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

        # تصحيح نطاق العزل: شمعة الـSweep نفسها مُستبعَدة صراحة من نافذة المقارنة
        # (sweep_idx + 1 لا sweep_idx) -- وإلا يبقى قاعها العميق جزءًا من prior_low
        # حتى في الحالات الحدّية القريبة جدًا من شمعة الـSweep، فيُرفض أي OB صالح يقع
        # مباشرة بعدها (بالضبط الموقع الأكثر شيوعًا لشمعة الـOB الحقيقية).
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
        mid_tested = False
        fully_filled = False

        for j in range(displacement_idx + 1, n):
            j_low = float(df_15m["low"].iloc[j])
            if j_low <= zone_high:
                touched = True
            if j_low <= ob_mid:
                mid_tested = True
            if j_low <= ob_low:   # تصحيح: ob_low بدل zone_low
                fully_filled = True
                break

        freshness_map = {"touched": touched, "mid_tested": mid_tested, "fully_filled": fully_filled}
        basis = getattr(Config, "FVG_FRESHNESS_BASIS", "fully_filled")
        fresh = not freshness_map.get(basis, fully_filled)

        has_fvg_confluence = False
        try:
            atr_disp = atr14.iloc[displacement_idx]
            atr_at_disp = float(atr_disp) if atr_disp == atr_disp else None
            has_fvg_confluence = find_fresh_fvg(df_15m, displacement_idx, atr_at_disp) is not None
        except Exception:
            pass

        return {
            "zone_low": zone_low,
            "zone_high": zone_high,
            "ob_low": ob_low,
            "fresh": fresh,
            "touched": touched,
            "mid_tested": mid_tested,
            "fully_filled": fully_filled,
            "has_fvg_confluence": has_fvg_confluence,
            "ob_idx": i,
            "zone_origin_candle": {
                "idx": i,
                "timestamp": str(df_15m.index[i]) if hasattr(df_15m.index, "is_all_dates") else str(df_15m["timestamp"].iloc[i] if "timestamp" in df_15m.columns else i),
                "open": float(df_15m["open"].iloc[i]),
                "high": float(df_15m["high"].iloc[i]),
                "low": float(df_15m["low"].iloc[i]),
                "close": float(df_15m["close"].iloc[i]),
            },
        }
    return None
