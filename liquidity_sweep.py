"""
liquidity_sweep.py
===================
الطبقة 4: Liquidity Sweep على فريم 15M.

Confirmed Swing Low -> Low < SwingLow ثم Close > SwingLow (أخذ سيولة ثم استعادة)
مع قيد العمق: 0.10 ATR <= penetration <= SWEEP_MAX_ATR (حد بنيوي أولي).
"""

from __future__ import annotations
from config import Config
from indicators import find_swing_lows
from indicators import find_significant_swing_lows


def find_liquidity_sweep(df_15m, atr14) -> dict | None:
    """
    ملاحظة تصميمية مهمة: بعد حدوث sweep ناجح (كسر ثم استعادة)، قاع شمعة الـsweep
    نفسها غالبًا يصبح -بعد شمعتين- "Confirmed Swing Low" جديد بحكم التعريف (لا يوجد
    ما يكسره بعد). لذلك لا يكفي أخذ آخر Swing Low مؤكد والبحث عن sweep بعده مباشرة؛
    يجب تجربة المرشحين من الأحدث إلى الأقدم حتى نجد Swing Low تم فعلًا اختراقه
    واستعادته بشمعة لاحقة ضمن حدود الـATR المسموحة.
    """
    n = len(df_15m)
    swing_lows = find_significant_swing_lows(
        df_15m,
        atr_series=atr14,
        lookback=Config.SWEEP_SWING_LOOKBACK,
        left=Config.SWEEP_SWING_LEFT,
        right=Config.SWEEP_SWING_RIGHT,
        min_prominence_atr=Config.SWEEP_MIN_PROMINENCE_ATR,
    )
    if not swing_lows:
        return None

    for swing_idx in reversed(swing_lows):
        swing_low_price = float(df_15m["low"].iloc[swing_idx])

        search_start = max(swing_idx + 1, n - Config.SWEEP_RECENCY_CANDLES)
        if search_start > n - 1:
            continue

        # جديد: لا نبحث أبعد من MAX_PIVOT_AGE شمعة بعد القاع نفسه
        max_i = min(n - 1, swing_idx + Config.SWEEP_MAX_PIVOT_AGE_CANDLES)
        if max_i < search_start:
            continue

        for i in range(search_start, max_i + 1):
            atr_val = float(atr14.iloc[i]) if atr14.iloc[i] == atr14.iloc[i] else None
            if not atr_val or atr_val <= 0:
                continue

            candle_low = float(df_15m["low"].iloc[i])
            candle_close = float(df_15m["close"].iloc[i])
            reclaim_threshold = swing_low_price + (Config.SWEEP_RECLAIM_BUFFER_ATR * atr_val)

            if candle_low < swing_low_price and candle_close > reclaim_threshold:
                penetration = swing_low_price - candle_low
                penetration_atr = penetration / atr_val
                if Config.SWEEP_MIN_ATR <= penetration_atr <= Config.SWEEP_MAX_ATR:
                    return {
                        "swing_idx": swing_idx,
                        "swing_low": swing_low_price,
                        "sweep_idx": i,
                        "sweep_low": candle_low,
                        "penetration_atr": penetration_atr,
                    }
    return None
