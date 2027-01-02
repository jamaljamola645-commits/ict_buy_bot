"""
signal_engine.py
================
المنسّق (orchestrator) الذي يربط كل الطبقات معًا:
  1) scan_symbol_for_new_setup(): يبحث عن Sweep -> Displacement -> منطقة دخول
     (FVG ثم Order Block ثم Breaker Block ثم OTE، انظر entry_zones.py) جديدة
     على رمز واحد.
  2) check_hard_gates(): يتحقق من الشروط الإلزامية الثمانية (NO TRADE إذا فشل أي منها).
  3) build_signal(): يبني إشارة الشراء النهائية (SL/TP/Net RR/EV/Score) بعد تفعيل الدخول،
     مع بوابة جودة إضافية عند Market Breadth متوسط (40-55%): تُشترَط حينها إشارة
     STRONG/PREMIUM فقط (بدل قبول أي إشارة تتجاوز SCORE_INVALID_MAX) -- هذا هو التطبيق
     الفعلي لسياسة "high_quality_only" التي كانت محسوبة في main.py دون أي أثر عملي.
"""

from __future__ import annotations
from config import Config
from indicators import atr
from liquidity_sweep import iter_liquidity_sweeps
from displacement import find_displacement
from entry_zones import find_entry_zone
from key_levels import (
    zone_level_context, describe_context_ar,
    historical_low_status, describe_historical_low_ar, describe_key_sweep_ar,
)
from risk_engine import (
    find_opposing_liquidity, compute_fib_targets,
    compute_blended_net_rr, compute_cost_r,
    compute_trade_ev, estimate_win_probability,
)
from scoring import (
    compute_quality_score,
    rescale_without_component,
    score_market_regime,
    score_htf_trend,
    score_liquidity_sweep,
    score_displacement,
    score_entry_zone_quality,
    score_volume,
    score_momentum,
    score_execution_quality,
    score_key_level,
)


def scan_symbol_for_new_setup(df_15m, df_1h=None, skip_fn=None, key_levels=None) -> dict | None:
    if df_15m is None or df_15m.empty:
        return None
    atr14 = atr(df_15m, 14)
    if atr14 is None or atr14.empty:
        return None

    n = len(df_15m)
    for sweep in iter_liquidity_sweeps(df_15m, atr14, key_levels=key_levels):
        if skip_fn is not None and skip_fn(sweep):
            continue

        displacement = find_displacement(df_15m, sweep, atr14)
        if not displacement or not isinstance(displacement, dict):
            continue

        disp_idx = displacement.get("displacement_idx")
        if disp_idx is None or not isinstance(disp_idx, (int, float)):
            continue
        if int(disp_idx) >= n - 1:
            continue   # انتظر إغلاق شمعة بعد الـDisplacement لتكتمل الـFVG

        zone = find_entry_zone(df_15m, sweep, displacement, atr14)
        if not zone or not isinstance(zone, dict):
            continue
          
        di = int(disp_idx)
        zdetail = zone.get("detail") if isinstance(zone.get("detail"), dict) else {}
        if zone.get("type") == "OTE" and zdetail.get("leg_high"):
            zone["leg_low"], zone["leg_high"] = zdetail["leg_low"], zdetail["leg_high"]   # قمة مؤكَّدة
        else:
            zone["leg_low"] = float(sweep["sweep_low"])
            zone["leg_high"] = float(df_15m["high"].iloc[di:].max())
          
        displacement["displacement_ts"] = str(df_15m.index[int(disp_idx)])
        return {
            "sweep": sweep, "displacement": displacement, "zone": zone,
            "atr_val": float(atr14.iloc[int(disp_idx)]), "atr_series": atr14,
        }
    return None

def compute_macro_warnings(regime: dict, breadth: dict) -> list[str]:
    """أسباب خطورة بيئة السوق العامة (رموز يترجمها telegram_notifier)."""
    warnings = []
    if regime.get("shock", True):   # الغياب = افتراض الأسوأ، كما في البوابة القديمة
        warnings.append("btc_shock")
    if not regime.get("trend_ok"):
        warnings.append("btc_trend_not_ok")
    if not regime.get("vol_regime_ok"):
        warnings.append("btc_volatility_not_ok")
    if breadth.get("breadth_pct", 0.0) < Config.BREADTH_WEAK_MIN:
        warnings.append("breadth_weak")
    return warnings
  
def check_hard_gates(
    regime: dict,
    htf_bias: dict,
    asset_quality: dict,
    sweep: dict | None,
    displacement: dict | None,
    zone: dict | None,
    net_rr: float | None,
) -> dict:
    regime = regime if isinstance(regime, dict) else {}
    htf_bias = htf_bias if isinstance(htf_bias, dict) else {}
    asset_quality = asset_quality if isinstance(asset_quality, dict) else {}

    gates = {
        "no_btc_shock": not regime.get("shock", True),
        "market_regime_acceptable": (bool(regime.get("trend_ok")) or bool(regime.get("recovery_mode")))
                                    and bool(regime.get("vol_regime_ok")),
        "asset_liquid_enough": bool(asset_quality.get("passed")),
        "htf_bullish_structure": bool(htf_bias.get("trend_ok")),
        "valid_liquidity_sweep": isinstance(sweep, dict) and bool(sweep),
        "valid_displacement": isinstance(displacement, dict) and bool(displacement),
        "fresh_entry_zone": isinstance(zone, dict) and bool(zone.get("fresh")),
        "net_rr_acceptable": (net_rr is not None) and (net_rr >= Config.MIN_BLENDED_NET_RR),
    }
    # بوابتا بيئة السوق تُسقطان الإشارة فقط إن كان ALLOW_HIGH_RISK_MACRO_SIGNALS=False؛
    # وإلا تتحولان إلى تحذير HIGH RISK (compute_macro_warnings) ولا تؤثران على القبول.
    macro_keys = {"no_btc_shock", "market_regime_acceptable"}
    allow_macro = getattr(Config, "ALLOW_HIGH_RISK_MACRO_SIGNALS", False)
    # هيكل 4H الخاص بالعملة: إن سُمح بـALLOW_COUNTER_HTF_SIGNALS لا يُسقط الإشارة بل يُوسَم HIGH RISK
    # (htf_counter_trend). قيمته تبقى ظاهرة في gates للتسجيل.
    allow_counter_htf = getattr(Config, "ALLOW_COUNTER_HTF_SIGNALS", False)
    required = {
        k: v for k, v in gates.items()
        if not (allow_macro and k in macro_keys)
        and not (allow_counter_htf and k == "htf_bullish_structure")
    }
    return {
        "passed": all(required.values()),
        "gates": gates,
        "failed": [k for k, v in required.items() if not v],
    }

def build_signal(
    symbol: str,
    entry: float,
    sl: float,
    atr_val: float,
    df_4h_htf,
    regime: dict,
    breadth: dict,
    htf_bias: dict,
    asset_quality: dict,
    rvol_val: float | None,
    sweep: dict,
    displacement: dict,
    zone: dict,
    confirmation: dict | None,
    key_levels: list | None = None,
) -> dict:
    """
    يبني الإشارة النهائية بعد تفعيل الدخول (retracement تحقق). يُرجع dict يحتوي دومًا
    "rejected": True/False. عند True يوضح السبب (hard gate فاشل / EV سلبي / score ضعيف
    / breadth متوسط يتطلب إشارة قوية).
    """
    sweep = sweep if isinstance(sweep, dict) else {}
    displacement = displacement if isinstance(displacement, dict) else {}
    zone = zone if isinstance(zone, dict) else {}
    regime = regime if isinstance(regime, dict) else {}
    breadth = breadth if isinstance(breadth, dict) else {}
    htf_bias = htf_bias if isinstance(htf_bias, dict) else {}
    asset_quality = asset_quality if isinstance(asset_quality, dict) else {}
    confirmation = confirmation if isinstance(confirmation, dict) else {}

    risk = entry - sl
    if risk <= 0:
        return {"rejected": True, "reason": "invalid_risk_non_positive"}
      
    _zh = zone.get("zone_high")
    if _zh is not None and atr_val and entry > _zh + Config.MAX_CHASE_ATR * atr_val:
        return {
            "rejected": True,
            "reason": "price_extended_chasing",
            "entry": entry,
            "zone_high": _zh,
        }
      
    fib_targets = None
    if Config.USE_FIB_TARGETS and zone.get("type", "FVG") in Config.FIB_TARGETS_ZONES:
        d = zone.get("detail") if isinstance(zone.get("detail"), dict) else {}
        fib_targets = compute_fib_targets(
            entry, sl,
            zone.get("leg_low", d.get("leg_low")),
            zone.get("leg_high", d.get("leg_high")),
        )

    if fib_targets:
        tp2 = fib_targets["tp2"]
        tp2_source = "fib_extension"
    else:
        atr_htf = atr(df_4h_htf, 14)
        tp2 = find_opposing_liquidity(
            df_4h_htf, entry, atr_htf, min_price=entry + Config.TP2_MIN_R * risk
        )
        tp2_source = "structure"
        if tp2 is None:
            tp2 = entry + Config.TP2_FALLBACK_R * risk
            tp2_source = "r_multiple_fallback"
      
    tp1 = fib_targets["tp1"] if fib_targets else entry + Config.TP1_R_MULTIPLE * risk
    tp1_close_pct = Config.TP1_CLOSE_PCT_FIB if fib_targets else Config.TP1_CLOSE_PCT
    spread_pct = asset_quality.get("spread_pct", 0.0)
    impact_pct = asset_quality.get("impact_pct", 0.0)

    net_rr = compute_blended_net_rr(
        entry=entry, sl=sl, tp1=tp1, tp2=tp2,
        spread_pct=spread_pct, execution_impact_pct=impact_pct,
        tp1_close_pct=tp1_close_pct,   # صريحة: لا نعتمد على الافتراضي لأن fib_targets قد تكون None
    )
    cost_r = compute_cost_r(entry, sl, spread_pct, impact_pct)
        # مستويات الصفقة تُسجَّل مع كل رفض لاحق (لتحليل العتبات بدقة من Neon لاحقًا)
    trade_levels = {
        "entry": entry,
        "sl": sl,
        "tp1": fib_targets["tp1"] if fib_targets else entry + Config.TP1_R_MULTIPLE * risk,
        "tp2": tp2,
        "tp3": fib_targets["tp3"] if fib_targets else None,
        "tp2_source": tp2_source,
        "risk_pct": round(risk / entry * 100.0, 4) if entry else None,
        "spread_pct": asset_quality.get("spread_pct"),
        "impact_pct": asset_quality.get("impact_pct"),
    }
    hard = check_hard_gates(regime, htf_bias, asset_quality, sweep, displacement, zone, net_rr)
    if not hard["passed"]:
        return {"rejected": True, "reason": "hard_gate_failed", "hard_gates": hard, "net_rr": net_rr, **trade_levels}
    macro_warnings = compute_macro_warnings(regime, breadth)
    if getattr(Config, "ALLOW_COUNTER_HTF_SIGNALS", False) and not hard["gates"].get("htf_bullish_structure"):
        macro_warnings.append("htf_counter_trend")

    kl_ctx = (
        zone_level_context(
            key_levels, zone.get("zone_low"), zone.get("zone_high"),
            sweep.get("sweep_low"), atr_val,
        )
        if (Config.KEY_LEVELS_ENABLED and key_levels) else None
    )

    hist_low = (
        historical_low_status(key_levels, sweep.get("sweep_low"), atr_val)
        if (Config.KEY_LEVELS_ENABLED and key_levels) else None
    )

    components = {
        "market_regime": score_market_regime(regime, breadth),
        "htf_trend": score_htf_trend(htf_bias),
        "liquidity_sweep": score_liquidity_sweep(sweep),
        "displacement": score_displacement(displacement),
        "entry_zone_quality": score_entry_zone_quality(zone, atr_val),
        "volume": score_volume(rvol_val),
        "momentum": (
            score_momentum(
                confirmation.get("rsi_rising", False),
                confirmation.get("rsi_value"),
                confirmation.get("ema_fast_gt_slow", False),
            )
            if confirmation
            else 0.0
        ),
        "execution_quality": score_execution_quality(
            asset_quality.get("spread_pct", 0.0), asset_quality.get("impact_pct", 0.0)
        ),
        "key_level": score_key_level(kl_ctx),
    }
    score = compute_quality_score(components)
    if "htf_counter_trend" in macro_warnings:
        # هيكل 4H معاكس سُمح به كإشارة HIGH RISK: لا نُعاقبه مرة ثانية بخسارة 20 نقطة htf_trend
        score = rescale_without_component(score, "htf_trend")
    # الحد الأدنى لتقييم SMC (يشمل الإشارات الموسومة htf_counter_trend بعد إعادة حساب نتيجتها بلا نقاط HTF)
    if score["total"] < Config.SMC_MIN_SCORE:
        return {
            "rejected": True, "reason": "score_below_smc_min", "score": score, "net_rr": net_rr,
            "score_required": Config.SMC_MIN_SCORE, "breadth_pct": breadth.get("breadth_pct", 0.0), **trade_levels,
        }
    ev = compute_trade_ev(score["total"], net_rr, cost_r)
    p_win_est = estimate_win_probability(score["total"])
    if Config.REQUIRE_POSITIVE_EV and ev <= 0:
        return {"rejected": True, "reason": "non_positive_expected_value", "ev": ev, "score": score, "net_rr": net_rr, **trade_levels}

    # بوابة النتيجة حسب اتساع السوق (Market Breadth) -- معطّلة افتراضيًا (ENFORCE_BREADTH_SCORE_GATE=False):
    # الاتساع الضعيف يظهر كوسم HIGH RISK (breadth_weak في compute_macro_warnings) ولا يرفض الإشارة.
    #   breadth >= BREADTH_STRONG_MIN (55%)  : لا شرط إضافي
    #   BREADTH_WEAK_MIN <= breadth < 55%    : متوسط -> النتيجة >= BREADTH_MEDIUM_MIN_SCORE
    #   breadth < BREADTH_WEAK_MIN (40%)     : ضعيف  -> النتيجة >= BREADTH_WEAK_MIN_SCORE
    breadth_pct = breadth.get("breadth_pct", 0.0)
    if breadth_pct < Config.BREADTH_WEAK_MIN:
        gate_reason, score_required = "breadth_weak_requires_min_score", Config.BREADTH_WEAK_MIN_SCORE
    elif breadth_pct < Config.BREADTH_STRONG_MIN:
        gate_reason, score_required = "breadth_medium_requires_min_score", Config.BREADTH_MEDIUM_MIN_SCORE
    else:
        gate_reason, score_required = None, None
    if (getattr(Config, "ENFORCE_BREADTH_SCORE_GATE", False)
            and score_required is not None and score["total"] < score_required):
        return {
            "rejected": True, "reason": gate_reason, "score": score, "net_rr": net_rr,
            "score_required": score_required, "breadth_pct": breadth_pct, **trade_levels,
        }

    if score["total"] < Config.SCORE_INVALID_MAX:
        return {"rejected": True, "reason": "score_below_invalid_threshold", "score": score, "net_rr": net_rr, **trade_levels}


    return {
        "rejected": False,
        "symbol": symbol,
        "entry": entry,
        "sl": sl,
        "tp1": tp1,
        "tp1_close_pct": tp1_close_pct,
        "tp3": fib_targets["tp3"] if fib_targets else None,
        "tp2": tp2,
        "net_rr": net_rr,
        "ev": ev,
        "p_win_est": p_win_est,
        "cost_r": cost_r,
        "score": score["total"],
        "rating": score["rating"],
        "score_breakdown": score["breakdown"],
        "sweep_penetration_atr": sweep.get("penetration_atr"),
        "displacement_body_atr": displacement.get("body_atr_ratio"),
        "rvol": rvol_val,
        "entry_zone_type": zone.get("type", "FVG"),
        "btc_regime_status": (
            "SHOCK" if regime.get("shock")
            else ("RECOVERY" if regime.get("recovery_mode")
                  else ("OK" if regime.get("trend_ok") and regime.get("vol_regime_ok") else "NOT_ACCEPTABLE"))
        ),
        "breadth_pct": breadth.get("breadth_pct", 0.0),
        "hard_gates": hard,
        "is_high_risk": bool(macro_warnings),
        "is_recovery": bool(regime.get("recovery_mode")),
        "macro_warnings": macro_warnings,
        "tp2_source": tp2_source,
        "confirmation_method": confirmation.get("method"),
        "key_level_context": kl_ctx,
        "key_level_note": describe_context_ar(kl_ctx),
        "historical_low": hist_low,
        "historical_low_note": describe_historical_low_ar(hist_low),
        "sweep_key_level": sweep.get("key_level"),
        "sweep_key_level_note": describe_key_sweep_ar(sweep),

    }
