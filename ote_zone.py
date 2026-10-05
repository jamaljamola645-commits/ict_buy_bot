"""
ote_zone.py
===========
Optimal Trade Entry: نطاق 0.62-0.79 من الساق الصاعدة الكاملة.
 - القمة لا تُعتمد إلا بعد إغلاقين متتاليين تحتها.
 - اشتراط توافق (Confluence) مع FVG / OB / Breaker (قابل للتعطيل).
"""

from __future__ import annotations
from config import Config


def _overlap(a_low, a_high, b_low, b_high) -> bool:
    return a_low <= b_high and a_high >= b_low


def _confirm_leg_high(df_15m, disp_idx: int):
    """أعلى قمة فعلية بعد الـDisplacement، وتُؤكَّد بإغلاقين متتاليين تحتها حتى آخر شمعة."""
    n = len(df_15m)
    need = getattr(Config, "OTE_SWING_CONFIRM_CLOSES", 2)
    high = float(df_15m["high"].iloc[disp_idx])
    hi_idx = disp_idx
    below = 0
    for j in range(disp_idx + 1, n):
        hj = float(df_15m["high"].iloc[j])
        cj = float(df_15m["close"].iloc[j])
        if hj > high:                 # قمة جديدة: تُلغى القمة السابقة ويُصفَّر العدّاد
            high, hi_idx, below = hj, j, 0
        elif cj < high:
            below += 1
        else:
            below = 0
    return high, hi_idx, below >= need   # بلا return مبكر


def _scan_bullish_fvgs(df_15m, start: int, hi_idx: int, zone_low: float, zone_high: float, atr14=None) -> list:
    """فجوات شرائية داخل الساق، تتقاطع مع نطاق OTE، بحجم كافٍ، ولم تُغلق بعد."""
    n = len(df_15m)
    min_h = getattr(Config, "IMBALANCE_MIN_HEIGHT_ATR", 0.0)
    found = []
    for i in range(max(0, start), hi_idx - 1):          # i+2 <= hi_idx
        gap_low = float(df_15m["high"].iloc[i])
        gap_high = float(df_15m["low"].iloc[i + 2])
        if gap_high <= gap_low or not _overlap(gap_low, gap_high, zone_low, zone_high):
            continue
        if atr14 is not None and min_h > 0:
            a = float(atr14.iloc[i + 1])
            if a == a and a > 0 and (gap_high - gap_low) < min_h * a:
                continue                                 # فجوة أصغر من الحد الأدنى
        if i + 3 < n and float(df_15m["low"].iloc[i + 3:].min()) <= gap_low:
            continue                                     # أُغلقت
        found.append("FVG")
        break
    return found


def _external_confluence(confluence_zones, zone_low: float, zone_high: float) -> list:
    hits = []
    for label, z in (confluence_zones or []):
        if not isinstance(z, dict) or z.get("fully_filled"):
            continue
        lo = z.get("zone_low", z.get("fvg_low"))
        hi = z.get("zone_high", z.get("fvg_high"))
        if lo is None or hi is None:
            continue
        if _overlap(float(lo), float(hi), zone_low, zone_high):
            hits.append(label)
    return hits


def find_ote_zone(df_15m, sweep: dict, displacement: dict, confluence_zones=None, atr14=None) -> dict | None:
    leg_low = float(sweep["sweep_low"])
    disp_idx = int(displacement["displacement_idx"])

    leg_high, hi_idx, confirmed = _confirm_leg_high(df_15m, disp_idx)
    if not confirmed:
        return None                       # القمة لم تُعتمد بعد -> لا OTE الآن

    leg_range = leg_high - leg_low
    if leg_range <= 0:
        return None

    shallow = getattr(Config, "OTE_FIB_SHALLOW", 0.62)
    deep = getattr(Config, "OTE_FIB_DEEP", 0.79)
    sweet = getattr(Config, "OTE_FIB_SWEET", 0.705)

    zone_high = leg_high - shallow * leg_range
    zone_low = leg_high - deep * leg_range
    ote_mid = leg_high - sweet * leg_range

    n = len(df_15m)
    touched = ce_tested = fully_filled = False
    for j in range(hi_idx + 1, n):
        j_low = float(df_15m["low"].iloc[j])
        if j_low <= zone_high:
            touched = True
        if j_low <= ote_mid:
            ce_tested = True
        if j_low <= zone_low:
            fully_filled = True
            break

    confluence = _scan_bullish_fvgs(df_15m, int(sweep.get("sweep_idx", 0)), hi_idx, zone_low, zone_high, atr14)
    confluence += _external_confluence(confluence_zones, zone_low, zone_high)
    has_conf = len(confluence) > 0
    conf_ok = has_conf or not getattr(Config, "OTE_REQUIRE_CONFLUENCE", True)

    return {
        "zone_low": zone_low,
        "zone_high": zone_high,
        "ote_mid": ote_mid,
        "fresh": (not touched) and conf_ok,
        "touched": touched,
        "ce_tested": ce_tested,
        "fully_filled": fully_filled,
        "leg_low": leg_low,
        "leg_high": leg_high,
        "leg_high_idx": hi_idx,
        "has_confluence": has_conf,
        "confluence": confluence,
    }
