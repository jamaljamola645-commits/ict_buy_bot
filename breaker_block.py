"""
breaker_block.py
==================
منطقة دخول بديلة: Breaker Block -- مع تحقق بنيوي من تحول القطبية (Polarity Flip).

البحث عن آخر شمعة هابطة (Bearish OB) عند الـ Swing Low والتي فشلت ودعمت الهبوط السابق،
ثم التأكد من اختراق السعر لأعلاها (zone_high) صعوداً بعد الـ Sweep/Reclaim لتأكيد
تحولها من مقاومة إلى دعم (Polarity Flip).

تعديلان جديدان بعد حادثة BCH:
- شرط تلازم الفجوة (BREAKER_REQUIRE_FVG_CONFLUENCE): يُفحص عند break_idx (شمعة
  الاختراق/Polarity Flip نفسها)، وليس displacement_idx -- المؤشران مستقلان
  بنيويًا، فلا خطر تطابق حرفي مع فشل OB لنفس السبب. فحص هندسي بحت بلا فلاتر
  حجم، عبر الدالة المشتركة has_bullish_imbalance في fvg.py.
- fresh يعتمد الآن على Config.FVG_FRESHNESS_BASIS (نفس آلية fvg.py/order_block.py)
  بدل touched دائمًا.
"""

from __future__ import annotations
from config import Config
from fvg import has_bullish_imbalance


def find_breaker_block(df_15m, sweep: dict, atr14) -> dict | None:
    swing_idx = sweep["swing_idx"]
    sweep_idx = sweep["sweep_idx"]
    reclaim_idx = sweep.get("reclaim_idx", sweep_idx)
    n = len(df_15m)
    lookback_start = max(0, swing_idx - Config.BREAKER_LOOKBACK)

    for i in range(swing_idx, lookback_start - 1, -1):
        o = float(df_15m["open"].iloc[i])
        c = float(df_15m["close"].iloc[i])
        if c >= o:
            continue

        atr_val = float(atr14.iloc[i]) if atr14.iloc[i] == atr14.iloc[i] else None
        if not atr_val or atr_val <= 0:
            continue

        body_atr_ratio = (o - c) / atr_val
        if body_atr_ratio < Config.BREAKER_MIN_BODY_ATR:
            continue

        iso_start = max(0, i - Config.BREAKER_ISOLATION_WINDOW)
        if i > iso_start:
            prior_low = float(df_15m["low"].iloc[iso_start:i].min())
            if float(df_15m["low"].iloc[i]) > prior_low:
                continue

        zone_low = c
        zone_high = o
        breaker_low = float(df_15m["low"].iloc[i])

        broken_above = False
        break_idx = -1
        for k in range(reclaim_idx + 1, n):
            if float(df_15m["close"].iloc[k]) > zone_high:
                broken_above = True
                break_idx = k
                break

        if not broken_above:
            continue

        # جديد: شرط تلازم الفجوة، مُطبَّق على break_idx تحديدًا
        if getattr(Config, "BREAKER_REQUIRE_FVG_CONFLUENCE", True):
            try:
                atr_break = atr14.iloc[break_idx]
                atr_at_break = float(atr_break) if atr_break == atr_break else None
            except Exception:
                atr_at_break = None
            if not has_bullish_imbalance(df_15m, break_idx, atr_val=atr_at_break):
                continue
              
        touched = False
        fully_filled = False
        midpoint = zone_low + 0.5 * (zone_high - zone_low)
        ce_tested = False

        for j in range(break_idx + 1, n):
            j_low = float(df_15m["low"].iloc[j])
            if j_low <= zone_high:
                touched = True
            if j_low <= midpoint:
                ce_tested = True
            if j_low <= zone_low:
                fully_filled = True
                break

        freshness_map = {"touched": touched,"ce_tested": ce_tested, "fully_filled": fully_filled}
        basis = getattr(Config, "FVG_FRESHNESS_BASIS", "fully_filled")
        fresh = not freshness_map.get(basis, fully_filled)

        return {
            "zone_low": zone_low,
            "zone_high": zone_high,
            "breaker_low": breaker_low,
            "fresh": fresh,
            "touched": touched,
            "ce_tested": ce_tested,
            "fully_filled": fully_filled,
            "breaker_idx": i,
            "break_idx": break_idx,
        }

    return None
