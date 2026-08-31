"""
displacement.py
================
الطبقة 5: تأكيد الـDisplacement بعد الـSweep (خلال 1-3 شموع).

Close > Open, Body >= 0.60 × ATR14, Close > previous minor swing high.
لا ندخل بمجرد وجود Order Block أو FVG -- لازم displacement حقيقي أولًا.
"""

from __future__ import annotations
from config import Config


def _minor_swing_high_before(df_15m, idx: int) -> float:
    """
    أعلى high ضمن نافذة قصيرة ومحلية (MINOR_SWING_LOOKBACK شمعة) تنتهي عند idx.
    نتعمّد استخدام أعلى قمة محلية بسيطة (بدل تعريف "confirmed swing high" المتماثل)
    لأن المقصود هنا هو الهيكل الصغير المباشر قبل الـsweep (الساق النازلة إلى القاع)،
    وليس قمة بنيوية أبعد قد تكون أعلى بالصدفة وتُصعّب كسرها دون داعٍ.
    """
    lookback_start = max(0, idx - Config.MINOR_SWING_LOOKBACK)
    return float(df_15m["high"].iloc[lookback_start : idx + 1].max())


def find_displacement(df_15m, sweep_idx: int, atr14) -> dict | None:
    n = len(df_15m)
    minor_high = _minor_swing_high_before(df_15m, sweep_idx)

    window_end = min(sweep_idx + Config.DISPLACEMENT_MAX_CANDLES, n - 1)
    for i in range(sweep_idx + 1, window_end + 1):
        o = float(df_15m["open"].iloc[i])
        c = float(df_15m["close"].iloc[i])
        atr_val = float(atr14.iloc[i]) if atr14.iloc[i] == atr14.iloc[i] else None
        if not atr_val or atr_val <= 0:
            continue

        bullish = c > o
        body = c - o
        body_atr_ratio = body / atr_val
        body_ok = body_atr_ratio >= Config.DISPLACEMENT_MIN_BODY_ATR
        structure_break = c > minor_high

        if bullish and body_ok and structure_break:
            return {
                "displacement_idx": i,
                "body": body,
                "body_atr_ratio": body_atr_ratio,
                "minor_swing_high": minor_high,
            }
    return None
