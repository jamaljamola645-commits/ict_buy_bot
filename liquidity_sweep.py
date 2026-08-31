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


def find_liquidity_sweep(df_15m, atr14) -> dict | None:
    """
    ملاحظة تصميمية مهمة: بعد حدوث sweep ناجح (كسر ثم استعادة)، قاع شمعة الـsweep
    نفسها غالبًا يصبح -بعد شمعتين- "Confirmed Swing Low" جديد بحكم التعريف (لا يوجد
    ما يكسره بعد). لذلك لا يكفي أخذ آخر Swing Low مؤكد والبحث عن sweep بعده مباشرة؛
    يجب تجربة المرشحين من الأحدث إلى الأقدم حتى نجد Swing Low تم فعلًا اختراقه
    واستعادته بشمعة لاحقة ضمن حدود الـATR المسموحة.
    """
    n = len(df_15m)
    swing_lows = find_swing_lows(
        df_15m,
        lookback=Config.SWEEP_SWING_LOOKBACK,
        left=Config.SWEEP_SWING_LEFT,
        right=Config.SWEEP_SWING_RIGHT,
    )
    if not swing_lows:
        return None

    for swing_idx in reversed(swing_lows):
        swing_low_price = float(df_15m["low"].iloc[swing_idx])

        # لا نبحث عن sweep إلا ضمن نافذة recency (نتجنب اعتبار sweep قديم كإشارة حية)
        search_start = max(swing_idx + 1, n - Config.SWEEP_RECENCY_CANDLES)
        if search_start > n - 1:
            continue

        for i in range(search_start, n):
            candle_low = float(df_15m["low"].iloc[i])
            candle_close = float(df_15m["close"].iloc[i])

            # 1- عرف atr_val أولاً
            atr_val = float(atr14.iloc[i]) if atr14.iloc[i] == atr14.iloc[i] else None
            if not atr_val or atr_val <= 0:
                continue

            # 2- احسب العمق
            penetration = swing_low_price - candle_low
            penetration_atr = penetration / atr_val

            # 3- تحقق من جميع الشروط (بما فيها الإغلاق القوي)
            if (
                candle_low < swing_low_price
                and candle_close > swing_low_price + (0.05 * atr_val)
                and Config.SWEEP_MIN_ATR <= penetration_atr <= Config.SWEEP_MAX_ATR
            ):
                return {
                    "swing_idx": swing_idx,
                    "swing_low": swing_low_price,
                    "sweep_idx": i,
                    "sweep_low": candle_low,
                    "penetration_atr": penetration_atr,
                }
    return None
