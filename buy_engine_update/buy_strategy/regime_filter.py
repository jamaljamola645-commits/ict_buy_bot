"""
buy_strategy/regime_filter.py
=============================
تصنيف حالة السوق (BTC + اتساع السوق) إلى: BULLISH / BEARISH / RANGE / HIGH_VOLATILITY / CRASH / RECOVERY / UNKNOWN،
وتحديد الاستراتيجيات المسموح بها في كل حالة.

التصنيف لا يعتمد على مؤشر واحد: EMA20/EMA50 وميلهما على 4H و1H، ATR والنسبة المئوية للتقلب،
حجم التداول، كفاءة الحركة (ER)، بنية القمم/القيعان القريبة، واتساع السوق.

لا يستورد market_regime.py (لم يُفحص بعد) ولا يغيّر سلوكه: يستقبل فقط قاموس regime الذي تحسبه main.py
ويقرأ منه المفاتيح التي يستخدمها main.py فعلًا ("shock", "recovery_mode") كمعلومة إضافية اختيارية.
"""

from __future__ import annotations

import logging

import pandas as pd

from . import ta
from .models import (BULLISH, BEARISH, RANGE, HIGH_VOLATILITY, CRASH, RECOVERY, UNKNOWN, MarketState)

log = logging.getLogger("ICT-Buy-Bot.buy.regime")


def _trend_flags(df: pd.DataFrame, slope_bars: int) -> dict:
    close = df["close"]
    e20, e50 = ta.ema(close, 20), ta.ema(close, 50)
    c, a, b = float(close.iloc[-1]), float(e20.iloc[-1]), float(e50.iloc[-1])
    prev50 = float(e50.iloc[-1 - slope_bars])
    slope50_pct = (b / prev50 - 1.0) * 100.0 if prev50 else 0.0
    return {
        "close": c, "ema20": a, "ema50": b, "slope50_pct": slope50_pct,
        "bull": bool(a > b and c > b and slope50_pct > 0),
        "bear": bool(a < b and c < b and slope50_pct < 0),
    }


def classify_market(btc_1h, btc_4h, breadth, smc_regime, cfg, now_iso: str = "") -> MarketState:
    """
    btc_1h/btc_4h: شموع مغلقة. breadth: {"breadth_pct","status"} أو None.
    smc_regime: قاموس main.py (اختياري) -- يُقرأ منه shock وrecovery_mode فقط كأدلة إضافية.
    """
    breadth_pct = None
    if isinstance(breadth, dict) and ta.finite(breadth.get("breadth_pct")):
        breadth_pct = float(breadth["breadth_pct"])
    smc_regime = smc_regime if isinstance(smc_regime, dict) else {}

    ok1, why1 = ta.validate_ohlcv(btc_1h, cfg.REGIME_MIN_1H, 60)
    ok4, why4 = ta.validate_ohlcv(btc_4h, cfg.REGIME_MIN_4H, 240)
    if not ok1 or not ok4:
        return MarketState(regime=UNKNOWN, allowed=(), breadth_pct=breadth_pct,
                           reasons=[f"btc_data_unusable:1h={why1}|4h={why4}"], computed_at=now_iso)

    h = btc_1h
    close, low, high = h["close"], h["low"], h["high"]
    a14 = ta.atr(h, 14)
    atr_last = ta.last_value(a14)
    if not atr_last:
        return MarketState(regime=UNKNOWN, breadth_pct=breadth_pct, reasons=["btc_atr_unavailable"], computed_at=now_iso)

    vr = ta.vol_ratio(h, 20)
    atr_pct_series = (a14 / close) * 100.0
    # نافذة تقلب BTC: نفضّل vol_percentile الجاهز من market_regime.py (30 يومًا) بدل إعادة حسابه؛
    # وإن لم يتوفر نحسبه بنفس دالة indicators.rolling_percentile على نافذة أقصر.
    smc_pctile = smc_regime.get("vol_percentile")
    vol_pctile = float(smc_pctile) if ta.finite(smc_pctile) else ta.rolling_percentile(atr_pct_series, cfg.HIGHVOL_WINDOW)

    c_now = float(close.iloc[-1])
    ret_4h_pct = (c_now / float(close.iloc[-5]) - 1.0) * 100.0
    hi_48 = float(high.iloc[-48:].max())
    drawdown_48h_pct = (c_now / hi_48 - 1.0) * 100.0
    low_24 = low.iloc[-24:]
    low_24_val = float(low_24.min())
    bars_since_low = int(len(low_24) - 1 - int(low_24.to_numpy().argmin()))
    bounce_pct = (c_now / low_24_val - 1.0) * 100.0

    # ---- حدث الانهيار: أي شرط خلال نافذة CRASH_LOOKBACK_BARS ----
    crash_event = bool(smc_regime.get("shock"))
    lb = int(cfg.CRASH_LOOKBACK_BARS)
    cl = close.iloc[-(lb + 4):]
    for i in range(4, len(cl)):
        if (float(cl.iloc[i]) / float(cl.iloc[i - 4]) - 1.0) * 100.0 <= -cfg.CRASH_DROP_4H_PCT:
            crash_event = True
            break
    if not crash_event:
        tail = h.iloc[-lb:]
        rng = (tail["high"] - tail["low"]) / a14.iloc[-lb:]
        red = tail["close"] < tail["open"]
        vrs = vr.iloc[-lb:]
        crash_event = bool(((rng >= cfg.CRASH_RANGE_ATR) & red & (vrs >= cfg.CRASH_VOL_RATIO)).any())

    # استقرار: القاع الأخير لم يتجدد خلال آخر 3 شموع والإغلاق فوق إغلاق الشمعة السابقة
    stabilizing = bool(bars_since_low >= 3 and c_now >= float(close.iloc[-2]))
    ema20_1h = float(ta.ema(close, 20).iloc[-1])

    # ---- الاتجاه ----
    t4 = _trend_flags(btc_4h, 6)
    t1 = _trend_flags(h, 6)
    score = (1 if t4["bull"] else 0) - (1 if t4["bear"] else 0) + (1 if t1["bull"] else 0) - (1 if t1["bear"] else 0)
    if breadth_pct is not None:
        if breadth_pct >= cfg.BREADTH_BULL_MIN:
            score += 1
        elif breadth_pct <= cfg.BREADTH_BEAR_MAX:
            score -= 1
    er = ta.efficiency_ratio(close, cfg.RANGE_ER_WINDOW)

    details = {
        "atr_pct": float(atr_pct_series.iloc[-1]), "vol_percentile": vol_pctile,
        "vol_percentile_source": "smc_regime" if ta.finite(smc_pctile) else "own_window",
        "ret_4h_pct": ret_4h_pct, "drawdown_48h_pct": drawdown_48h_pct,
        "bounce_from_24h_low_pct": bounce_pct, "bars_since_24h_low": bars_since_low,
        "crash_event": crash_event, "stabilizing": stabilizing, "trend_score": score, "er": er,
        "trend_4h": t4, "trend_1h": t1, "vol_ratio_last": ta.last_value(vr),
    }
    reasons: list = []

    if crash_event and not stabilizing:
        regime = CRASH
        reasons.append("btc_selloff_active")
    elif ((crash_event or drawdown_48h_pct <= -cfg.RECOVERY_MIN_DRAWDOWN_PCT or bool(smc_regime.get("recovery_mode")))
          and stabilizing and bounce_pct >= cfg.RECOVERY_MIN_BOUNCE_PCT and c_now >= ema20_1h * 0.995):
        regime = RECOVERY
        reasons.append("btc_rebounding_after_selloff")
    elif ta.finite(vol_pctile) and vol_pctile >= cfg.HIGHVOL_PCTILE:
        regime = HIGH_VOLATILITY
        reasons.append(f"atr_percentile={vol_pctile:.0f}")
    elif score >= 2:
        regime = BULLISH
        reasons.append("trend_score>=2")
    elif score <= -2:
        regime = BEARISH
        reasons.append("trend_score<=-2")
    elif abs(score) == 1 and ta.finite(er) and er >= cfg.TREND_ER_MIN:
        regime = BULLISH if score > 0 else BEARISH
        reasons.append("mixed_trend_with_directional_efficiency")
    else:
        regime = RANGE
        reasons.append("no_clear_trend")

    allowed = tuple(
        s for s in cfg.ALLOWED_BY_REGIME.get(regime, ()) if cfg.STRATEGY_ENABLED.get(s, False)
    )
    return MarketState(
        regime=regime, allowed=allowed, btc_crash_active=(regime == CRASH),
        btc_stabilizing=stabilizing, breadth_pct=breadth_pct, reasons=reasons,
        details=details, computed_at=now_iso,
    )
