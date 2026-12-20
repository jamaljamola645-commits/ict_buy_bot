"""
scoring.py
==========
الطبقة 14: Signal Scoring.

Hard Gates (يجب أن تكون كلها True وإلا NO TRADE):
  No BTC shock, Market regime acceptable, Asset liquid enough,
  4H bullish structure, Valid liquidity sweep, Valid displacement,
  Fresh FVG, Net RR acceptable.

Quality Score (0-100) لا يقرر الدخول من عدمه، بل يصنّف جودة الصفقة:
  <55 INVALID | 55-69 WEAK | 70-79 MODERATE | 80-89 STRONG | 90+ PREMIUM
"""

from __future__ import annotations
from config import Config


def _clip01(x: float) -> float:
    return max(0.0, min(1.0, x))


def _linear_score(value: float, low: float, high: float) -> float:
    """0 عند low أو أقل، 1 عند high أو أكثر، خطي بينهما."""
    if high == low:
        return 1.0 if value >= high else 0.0
    return _clip01((value - low) / (high - low))


def _bell_score(value: float, sweet_low: float, sweet_high: float, margin: float) -> float:
    """1.0 داخل [sweet_low, sweet_high]، ويتناقص خطيًا كلما ابتعدنا بمقدار margin خارجها."""
    if sweet_low <= value <= sweet_high:
        return 1.0
    if value < sweet_low:
        return _clip01(1 - (sweet_low - value) / margin) if margin > 0 else 0.0
    return _clip01(1 - (value - sweet_high) / margin) if margin > 0 else 0.0


def score_market_regime(regime: dict, breadth: dict) -> float:
    """يدمج جودة نظام BTC (trend/vol percentile) مع Market Breadth في مكوّن واحد (20 نقطة)."""
    if regime.get("shock"):
        return 0.0
    if not regime.get("trend_ok") and not regime.get("recovery_mode"):
        return 0.0
    trend_strength = regime.get("trend_strength", 1.0)
    vol_pctl = regime.get("vol_percentile")
    vol_score = _bell_score(vol_pctl, Config.VOL_PCTL_LOW, Config.VOL_PCTL_HIGH, margin=20) \
        if vol_pctl is not None else 0.5
    breadth_pct = breadth.get("breadth_pct", 0.0)
    breadth_score = _linear_score(breadth_pct, Config.BREADTH_WEAK_MIN, Config.BREADTH_STRONG_MIN + 15)
    return _clip01(0.35 * vol_score + 0.35 * breadth_score + 0.30 * trend_strength)

def score_htf_trend(htf: dict) -> float:
    if not htf.get("trend_ok"):
        return 0.0
    slope_factor = 1.0 if htf.get("slope_up", True) else 0.8
    rsi_val = htf.get("rsi_value")
    if rsi_val is None:
        return 0.6 * slope_factor
    if rsi_val >= Config.HTF_RSI_MIN:
        return 1.0 * slope_factor      # RSI المرتفع في اتجاه صاعد قوة، لا عقوبة
    dist = Config.HTF_RSI_MIN - rsi_val
    return _clip01(0.6 - dist / 50.0) * slope_factor


def score_liquidity_sweep(sweep: dict) -> float:
    pen = sweep.get("penetration_atr", 0.0)
    # أفضل منطقة: قريبة من 0.10-0.35 ATR (sweep نظيف وليس اختراقًا عميقًا)
    return _bell_score(pen, Config.SWEEP_MIN_ATR, 0.35, margin=0.65)


def score_displacement(disp: dict) -> float:
    ratio = disp.get("body_atr_ratio", 0.0)
    # 0.60 ATR = حد أدنى (score منخفض)، 1.5 ATR وما فوق = قوة كاملة
    return _linear_score(ratio, Config.DISPLACEMENT_MIN_BODY_ATR, 1.5)


def score_entry_zone_quality(zone: dict, atr_val: float) -> float:
    """
    جودة المنطقة = قاعدة حسب النوع (FVG >= OB >= BREAKER >= OTE) + مكافأة حجم (حتى ZONE_SIZE_BONUS_MAX).
    OTE: بلا مكافأة حجم، لكن يحصل على مكافأة توافق إن تقاطع مع FVG/OB/Breaker.
    """
    if not zone.get("fresh"):
        return 0.0
    ztype = zone.get("type", "FVG")
    base = Config.ZONE_TYPE_BASE_QUALITY.get(ztype, 0.5)

    if ztype == "OTE":
        detail = zone.get("detail") if isinstance(zone.get("detail"), dict) else {}
        bonus = getattr(Config, "OTE_CONFLUENCE_BONUS", 0.20) if detail.get("has_confluence") else 0.0
        return _clip01(base + bonus)

    if not atr_val or atr_val <= 0:
        return base
    gap_atr = (zone.get("zone_high", 0.0) - zone.get("zone_low", 0.0)) / atr_val
    return _clip01(base + Config.ZONE_SIZE_BONUS_MAX * _linear_score(gap_atr, 0.05, 0.5))


def score_volume(rvol: float | None) -> float:
    if rvol is None or rvol != rvol:
        return 0.0
    return _linear_score(rvol, Config.RVOL_MIN, Config.RVOL_STRONG)


def score_momentum(rsi_rising: bool, rsi_val: float | None, ema_fast_gt_slow: bool) -> float:
    score = 0.0
    if rsi_val is not None and rsi_val >= Config.CONFIRM_RSI_MIN:
        score += 0.5
    if rsi_rising:
        score += 0.25
    if ema_fast_gt_slow:
        score += 0.25
    return _clip01(score)

def score_key_level(ctx: dict | None) -> float:
    """قرب منطقة الدخول من قاع/دعم مهم (key_levels.zone_level_context)."""
    if not ctx or not ctx.get("near_support"):
        return 0.0
    return _clip01(ctx.get("support_score", 0.0))
  
def score_execution_quality(spread_pct: float, impact_pct: float) -> float:
    spread_score = _linear_score(spread_pct, Config.MAX_SPREAD_PCT, 0.0)
    impact_score = _linear_score(impact_pct, Config.MAX_EXECUTION_IMPACT_PCT, 0.0)
    return _clip01(0.5 * spread_score + 0.5 * impact_score)


def compute_quality_score(components: dict) -> dict:
    """
    components: dict بمفاتيح تطابق Config.SCORE_WEIGHTS، كل قيمة 0..1.
    """
    total = 0.0
    breakdown = {}
    for key, weight in Config.SCORE_WEIGHTS.items():
        sub = _clip01(components.get(key, 0.0))
        contribution = sub * weight
        breakdown[key] = round(contribution, 2)
        total += contribution

    total = round(min(total, 100.0), 2)
    return {"total": total, "rating": _rating_for(total), "breakdown": breakdown}


def _rating_for(total: float) -> str:
    if total < Config.SCORE_INVALID_MAX:
        return "INVALID"
    if total < Config.SCORE_WEAK_MAX:
        return "WEAK"
    if total < Config.SCORE_MODERATE_MAX:
        return "MODERATE"
    if total < Config.SCORE_STRONG_MAX:
        return "STRONG"
    return "PREMIUM"


def rescale_without_component(score: dict, key: str) -> dict:
    """
    يعيد حساب النتيجة بعد استبعاد مكوّن واحد (وزنه يُحذف من المقام أيضًا)، بحيث تُقاس الإشارة
    على بقية المكوّنات فقط: total = (مجموع المكوّنات بدون key) / (مجموع الأوزان - وزن key) * 100.
    تُستخدم للإشارات الموسومة htf_counter_trend حتى لا تُعاقَب مرتين على هيكل 4H
    (مرة بالبوابة المخففة ومرة بخسارة نقاط htf_trend).
    """
    weights = Config.SCORE_WEIGHTS
    w_key = weights.get(key, 0)
    denom = sum(weights.values()) - w_key
    if denom <= 0:
        return score
    raw_without = sum(v for k, v in score["breakdown"].items() if k != key)
    total = round(min(raw_without / denom * 100.0, 100.0), 2)
    breakdown = {k: v for k, v in score["breakdown"].items() if k != key}
    return {
        "total": total,
        "rating": _rating_for(total),
        "breakdown": breakdown,
        "rescaled_without": key,
        "raw_total": score["total"],
    }
