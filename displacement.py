"""
displacement.py
================
الطبقة 5: تأكيد الـDisplacement بعد الـSweep والـReclaim (خلال 1-3 شموع من الـReclaim).

Close > Open, Body >= 0.60 × ATR14, Close > previous minor swing high.
لا نعتمد الحركة الاندفاعية إلا بعد تأكيد استعادة المستوى (Reclaim).
"""

from __future__ import annotations
from config import Config


def _minor_swing_high_before(df_15m, idx: int) -> float:
    """
    أعلى high ضمن نافذة قصيرة ومحلية (MINOR_SWING_LOOKBACK شمعة) تنتهي قبل idx مباشرة.
    تم استبعاد شمعة الـ Sweep نفسها (idx) من الحساب حتى لا تدخل ذيولها العلوية
    في تحديد الهيكل السابق.
    """
    lookback_start = max(0, idx - Config.MINOR_SWING_LOOKBACK)
    if lookback_start >= idx:
        lookback_start = max(0, idx - 1)
    
    # استخدام idx كحد علوي غير شامل حتى لا يتم تضمين شمعة الـ sweep
    return float(df_15m["high"].iloc[lookback_start:idx].max())


def find_displacement(df_15m, sweep: dict, atr14) -> dict | None:
    """
    يبحث عن شمعة Displacement صاعدة بعد شمعة الاستعادة (reclaim_idx).
    """
    n = len(df_15m)
    sweep_idx = sweep["sweep_idx"]
    
    # يبدأ البحث بعد شمعة الـ Reclaim المحددة في liquidity_sweep.py
    reclaim_idx = sweep.get("reclaim_idx", sweep_idx)
    
    # حساب القمة المحلية السابقة لقاع الـ Sweep (قبل شمعة الـ Sweep نفسها)
    minor_high = _minor_swing_high_before(df_15m, sweep_idx)

    window_end = min(reclaim_idx + Config.DISPLACEMENT_MAX_CANDLES, n - 1)
    for i in range(reclaim_idx + 1, window_end + 1):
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
