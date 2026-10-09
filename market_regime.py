"""
market_regime.py
=================
الطبقة 0: هل بيئة السوق (BTC) تسمح أصلًا بالبحث عن صفقات Long؟

يُنتج:
- trend_ok           : اتجاه BTC صاعد (EMA200/EMA50/slope/RSI)
- trend_fail_reasons : أسباب فشل trend_ok تحديدًا (تشخيص فقط)
- vol_regime_ok      : تقلب BTC ضمن نطاق صحي (percentile 20-85 آخر 30 يوم)
- vol_percentile     : قيمة الـpercentile نفسها
- vol_window_bars    : عدد الشموع الفعلي المستخدم لحساب الـpercentile
                        (قد يكون أقل من 720 إذا كانت البيانات المتاحة أقل؛
                        rolling_percentile تُقلّص النافذة تلقائيًا ولا تُرجع NaN لهذا السبب)
- vol_fail_reason    : سبب فشل vol_regime_ok إن فشل (منخفض جدًا/مرتفع جدًا/NaN)
- shock              : True إذا كان السوق في حالة صدمة هبوطية -> NO NEW LONGS فورًا
                        (الصدمة هبوطية فقط: الصعود الحاد لا يُعتبر صدمة في بوت شراء فقط)
- shock_reasons      : قائمة أسباب الصدمة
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
                        prior_breadth_pct: float | None = None,
                        breadth_min_recent: float | None = None) -> dict:
    """
    btc_1h: OHLCV على فريم 1H لعملة BTC/USDT (يفضل >= 400 شمعة لدعم EMA200 + نافذة التقلب).
    breadth_pct / prior_breadth_pct: اختياريان، لتفعيل شرط "تدهور الـbreadth" ضمن شروط الصدمة.
    """
    close = btc_1h["close"]
    ema_fast = ema(close, Config.BTC_EMA_FAST)
    ema_slow = ema(close, Config.BTC_EMA_SLOW)
    rsi14 = rsi(close, Config.BTC_RSI_PERIOD)
    atr14 = atr(btc_1h, 14)

    price_above_slow = bool(close.iloc[-1] > ema_slow.iloc[-1])
    fast_above_slow = bool(ema_fast.iloc[-1] > ema_slow.iloc[-1])

    fast_slope_up = bool(
        len(ema_fast) > Config.BTC_EMA_SLOPE_LOOKBACK_BARS
        and (ema_fast.iloc[-1] - ema_fast.iloc[-1 - Config.BTC_EMA_SLOPE_LOOKBACK_BARS])
            > Config.BTC_EMA_SLOPE_MIN_PCT * ema_fast.iloc[-1 - Config.BTC_EMA_SLOPE_LOOKBACK_BARS]
    )
    rsi_value = float(rsi14.iloc[-1]) if not pd.isna(rsi14.iloc[-1]) else None
    rsi_ok = bool(rsi_value is not None and rsi_value > Config.BTC_RSI_MIN)

    confirmed_downtrend = (not price_above_slow) and (not fast_above_slow)
    trend_ok = bool((not confirmed_downtrend) and rsi_ok)
    trend_strength = (int(price_above_slow) + int(fast_above_slow)
                      + int(fast_slope_up) + int(rsi_ok)) / 4.0

    trend_fail_reasons = []
    if confirmed_downtrend:
        trend_fail_reasons.append("confirmed_downtrend(close<ema200 & ema50<ema200)")
    if not rsi_ok:
        trend_fail_reasons.append(
            f"rsi_below_min({rsi_value:.2f}<={Config.BTC_RSI_MIN})" if rsi_value is not None else "rsi_nan"
        )

    # --- Volatility regime --- (بلا تغيير: قرار المستخدم الإبقاء على الحد الأعلى 85)
    atr_pct_series = atr14 / close
    lookback_bars = Config.VOL_LOOKBACK_DAYS * 24
    vol_percentile = rolling_percentile(atr_pct_series, lookback_bars)
    vol_window_bars = min(lookback_bars, len(atr_pct_series))
    vol_low = bool(not pd.isna(vol_percentile) and vol_percentile < Config.VOL_PCTL_LOW)
    vol_regime_ok = bool(
        not pd.isna(vol_percentile)
        and vol_percentile <= Config.VOL_PCTL_HIGH
        and (not Config.VOL_LOW_IS_HARD_GATE or not vol_low)
    )
    vol_fail_reason = None
    if not vol_regime_ok:
        if pd.isna(vol_percentile):
            vol_fail_reason = "vol_percentile_nan"
        elif vol_percentile < Config.VOL_PCTL_LOW:
            vol_fail_reason = f"volatility_too_low(pctl={vol_percentile:.1f})"
        else:
            vol_fail_reason = f"volatility_too_high(pctl={vol_percentile:.1f})"

    # --- Shock detection ---
    # تصحيح: الصدمة هنا هبوطية فقط (البوت شراء فقط). سابقًا كانت abs(return)
    # ودون فحص اتجاه الشمعة، فكانت شمعة صاعدة عنيفة تُعتبر صدمة مثل الهابطة.
    shock_reasons = []

    returns = close.pct_change()
    one_atr_pct = atr_pct_series.iloc[-1]
    current_return = returns.iloc[-1]
    if not pd.isna(one_atr_pct) and one_atr_pct > 0 and not pd.isna(current_return):
        # هبوط فقط: -current_return موجب عندما تكون الشمعة هابطة
        if -current_return > Config.SHOCK_RETURN_ATR_MULT * one_atr_pct:
            shock_reasons.append("return_shock")

    rng = btc_1h["high"] - btc_1h["low"]
    lookback = min(Config.SHOCK_RANGE_LOOKBACK, len(rng) - 1)
    if lookback >= 5:
        median_range = rng.iloc[-lookback - 1 : -1].median()
        current_range = rng.iloc[-1]
        vol_window = btc_1h["volume"].iloc[-lookback - 1 : -1]
        vmean, vstd = vol_window.mean(), vol_window.std()
        vol_z = (btc_1h["volume"].iloc[-1] - vmean) / vstd if vstd and vstd > 0 else 0.0
        last_candle_bearish = float(btc_1h["close"].iloc[-1]) < float(btc_1h["open"].iloc[-1])
        if last_candle_bearish and median_range > 0 \
                and current_range > Config.SHOCK_RANGE_MULT * median_range \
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
    # --- Recovery mode: استقرار بعد تصحيح حاد (الاتجاه البطيء لم يتحول بعد) ---
    breadth_rebound = None
    recovery_mode = False
    if breadth_pct is not None and breadth_min_recent is not None:
        breadth_rebound = breadth_pct - breadth_min_recent
        recovery_mode = bool(
            getattr(Config, "ALLOW_RECOVERY_MODE", False)
            and (not trend_ok) and (not shock) and vol_regime_ok and rsi_ok
            and breadth_pct >= Config.RECOVERY_MIN_BREADTH_PCT
            and breadth_rebound >= Config.RECOVERY_BREADTH_REBOUND_PP
        )
      
    return {
        "trend_ok": trend_ok,
        "trend_fail_reasons": trend_fail_reasons,
        "vol_regime_ok": vol_regime_ok,
        "vol_percentile": vol_percentile,
        "vol_window_bars": vol_window_bars,
        "vol_fail_reason": vol_fail_reason,
        "shock": shock,
        "shock_reasons": shock_reasons,
        "rsi": rsi_value,
        "close": float(close.iloc[-1]),
        "trend_strength": trend_strength,
        "recovery_mode": recovery_mode,
        "breadth_rebound_pp": breadth_rebound,
        "vol_low": vol_low,
    }
