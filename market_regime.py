"""
market_regime.py
=================
الطبقة 0: هل بيئة السوق (BTC) تسمح أصلًا بالبحث عن صفقات Long؟

يُنتج:
- trend_ok       : اتجاه BTC صاعد (EMA200/EMA50/slope/RSI)
- vol_regime_ok  : تقلب BTC ضمن نطاق صحي (percentile 20-85 آخر 30 يوم)
- vol_percentile : قيمة الـpercentile نفسها (تُستخدم لاحقًا في التسجيل)
- shock          : True إذا كان السوق في حالة صدمة -> NO NEW LONGS فورًا
- shock_reasons  : قائمة أسباب الصدمة (لأغراض logging/تشخيص)
"""

from __future__ import annotations
import pandas as pd

from config import Config
from indicators import ema, rsi, atr, rolling_percentile


def _check_downside_shock_displacement(btc_1h: pd.DataFrame, atr14: pd.Series) -> bool:
    o = btc_1h["open"].iloc[-1]
    c = btc_1h["close"].iloc[-1]
    a = atr14.iloc[-1]
    if pd.isna(a) or a <= 0:
        return False
    bearish_body = o - c
    return bearish_body >= Config.SHOCK_DOWN_DISPLACEMENT_ATR_MULT * a


def compute_btc_regime(btc_1h: pd.DataFrame, breadth_pct: float | None = None,
                        prior_breadth_pct: float | None = None) -> dict:
    """
    btc_1h: OHLCV على فريم 1H لعملة BTC/USDT (يفضل >= 400 شمعة لدعم EMA200 + نافذة التقلب).
    breadth_pct / prior_breadth_pct: اختياريان، لتفعيل شرط "تدهور الـbreadth" ضمن شروط الصدمة.
    """
    close = btc_1h["close"]
    ema_fast = ema(close, Config.BTC_EMA_FAST)
    ema_slow = ema(close, Config.BTC_EMA_SLOW)
    rsi14 = rsi(close, Config.BTC_RSI_PERIOD)
    atr14 = atr(btc_1h, 14)

    trend_ok = bool(
        close.iloc[-1] > ema_slow.iloc[-1]
        and ema_fast.iloc[-1] > ema_slow.iloc[-1]
        and (ema_fast.iloc[-1] - ema_fast.iloc[-2]) > 0
        and rsi14.iloc[-1] > Config.BTC_RSI_MIN
    )

    # --- Volatility regime ---
    atr_pct_series = atr14 / close
    lookback_bars = Config.VOL_LOOKBACK_DAYS * 24  # bars 1H في اليوم
    vol_percentile = rolling_percentile(atr_pct_series, lookback_bars)
    vol_regime_ok = (
        not pd.isna(vol_percentile)
        and Config.VOL_PCTL_LOW <= vol_percentile <= Config.VOL_PCTL_HIGH
    )

    # --- Shock detection ---
    shock_reasons = []

    returns = close.pct_change()
    one_atr_pct = atr_pct_series.iloc[-1]
    current_return = returns.iloc[-1]
    if not pd.isna(one_atr_pct) and one_atr_pct > 0 and not pd.isna(current_return):
        if abs(current_return) > Config.SHOCK_RETURN_ATR_MULT * one_atr_pct:
            shock_reasons.append("return_shock")

    rng = btc_1h["high"] - btc_1h["low"]
    lookback = min(Config.SHOCK_RANGE_LOOKBACK, len(rng) - 1)
    if lookback >= 5:
        median_range = rng.iloc[-lookback - 1 : -1].median()
        current_range = rng.iloc[-1]
        vol_window = btc_1h["volume"].iloc[-lookback - 1 : -1]
        vmean, vstd = vol_window.mean(), vol_window.std()
        vol_z = (btc_1h["volume"].iloc[-1] - vmean) / vstd if vstd and vstd > 0 else 0.0
        if median_range > 0 and current_range > Config.SHOCK_RANGE_MULT * median_range \
                and vol_z > Config.SHOCK_VOL_ZSCORE_MIN:
            shock_reasons.append("range_and_volume_shock")

    if _check_downside_shock_displacement(btc_1h, atr14):
        breadth_deteriorating = False
        if breadth_pct is not None and prior_breadth_pct is not None:
            breadth_deteriorating = (prior_breadth_pct - breadth_pct) >= Config.SHOCK_BREADTH_DROP_PP
        elif breadth_pct is not None:
            breadth_deteriorating = breadth_pct < Config.BREADTH_WEAK_MIN
        if breadth_deteriorating:
            shock_reasons.append("downside_displacement_with_breadth_deterioration")

    shock = len(shock_reasons) > 0

    return {
        "trend_ok": trend_ok,
        "vol_regime_ok": vol_regime_ok,
        "vol_percentile": vol_percentile,
        "shock": shock,
        "shock_reasons": shock_reasons,
        "rsi": float(rsi14.iloc[-1]) if not pd.isna(rsi14.iloc[-1]) else None,
        "close": float(close.iloc[-1]),
    }
