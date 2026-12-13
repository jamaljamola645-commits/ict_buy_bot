"""
liquidity_sweep.py
===================
الطبقة 4: Liquidity Sweep على فريم 15M.

Confirmed Swing Low -> Low < SwingLow ثم Close > SwingLow (أخذ سيولة ثم استعادة)
يدعم أخذ السيولة في شمعة (Sweep) والاستعادة (Reclaim) في نفس الشمعة أو خلال عدد محدود من الشموع التالية.
مع قيد العمق: 0.10 ATR <= penetration <= SWEEP_MAX_ATR (حد بنيوي أولي).
"""

from __future__ import annotations
from config import Config
from indicators import find_significant_swing_lows


def _iter_swing_sweeps(df_15m, atr14):
    """
    ملاحظة تصميمية مهمة: بعد حدوث sweep ناجح (كسر ثم استعادة)، قاع شمعة الـsweep
    نفسها غالبًا يصبح -بعد شمعتين- "Confirmed Swing Low" جديد بحكم التعريف (لا يوجد
    ما يكسره بعد). لذلك لا يكفي أخذ آخر Swing Low مؤكد والبحث عن sweep بعده مباشرة؛
    يجب تجربة المرشحين من الأحدث إلى الأقدم حتى نجد Swing Low تم فعلًا اختراقه
    واستعادته بشمعة لاحقة ضمن حدود الـATR المسموحة.
    """
    if df_15m is None or df_15m.empty or atr14 is None or len(atr14) == 0:
        return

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
        return

    # الحد الأقصى لعدد الشموع المسموح بها لتحقيق الـ Reclaim بعد الـ Sweep
    max_reclaim_candles = getattr(Config, "SWEEP_MAX_RECLAIM_CANDLES", 3)

    for swing_idx in reversed(swing_lows):
        swing_low_price = float(df_15m["low"].iloc[swing_idx])

        search_start = max(swing_idx + 1, n - Config.SWEEP_RECENCY_CANDLES)
        if search_start > n - 1:
            continue

        # لا نبحث أبعد من MAX_PIVOT_AGE شمعة بعد القاع نفسه
        max_i = min(n - 1, swing_idx + Config.SWEEP_MAX_PIVOT_AGE_CANDLES)
        if max_i < search_start:
            continue
            
        # أول شمعة اخترقت القاع بعد تكوّنه: منها يُقاس العمق الحقيقي
        below = (df_15m["low"].iloc[swing_idx + 1:] < swing_low_price).to_numpy()
        if not below.any():
            continue
        first_breach_idx = swing_idx + 1 + int(below.argmax())

        found_for_this_swing = False
        for i in range(search_start, max_i + 1):
            # قاع أُغلقت تحته شمعة قبل شمعة الـSweep = مكسور، وليس سيولة تُسحب
            if (df_15m["close"].iloc[swing_idx + 1:i] < swing_low_price).any():
                break
            if found_for_this_swing:
                break
            atr_val = float(atr14.iloc[i]) if atr14.iloc[i] == atr14.iloc[i] else None
            if not atr_val or atr_val <= 0:
                continue

            candle_low = float(df_15m["low"].iloc[i])

            # 1. فحص حدوث كسر للقاع (أخذ سيولة Sweep)
            if candle_low < swing_low_price:
                # 2. البحث عن شمعة الاستعادة (Reclaim) ابتداءً من شمعة الـ Sweep نفسها إلى max_reclaim_candles
                max_r = min(n - 1, i + max_reclaim_candles)
                for r in range(i, max_r + 1):
                    atr_r = float(atr14.iloc[r]) if atr14.iloc[r] == atr14.iloc[r] else atr_val
                    if not atr_r or atr_r <= 0:
                        atr_r = atr_val

                    r_close = float(df_15m["close"].iloc[r])
                    reclaim_threshold = swing_low_price + (Config.SWEEP_RECLAIM_BUFFER_ATR * atr_r)

                    if r_close > reclaim_threshold:
                        # تم إغلاق الشمعة فوق المستوى (Reclaim ناجح)
                        # أدنى قاع من أول اختراق للمستوى حتى الـReclaim (لا من الشمعة i فقط)
                        sweep_window_low = float(df_15m["low"].iloc[first_breach_idx : r + 1].min())
                        penetration = swing_low_price - sweep_window_low
                        penetration_atr = penetration / atr_val

                        if Config.SWEEP_MIN_ATR <= penetration_atr <= Config.SWEEP_MAX_ATR:
                            yield {
                                "swing_idx": int(swing_idx),
                                "swing_low": swing_low_price,
                                "sweep_idx": int(i),
                                "reclaim_idx": int(r),
                                "sweep_low": sweep_window_low,
                                "penetration_atr": penetration_atr,
                            }
                            found_for_this_swing = True
                            break
                        # اختراق أعمق من الحد: هذا القاع مرفوض نهائيًا (لا تُجرَّب شمعة لاحقة)
                        if penetration_atr > Config.SWEEP_MAX_ATR:
                            found_for_this_swing = True
                            break
                        # اختراق أقل من الحد الأدنى: قد يتعمق في شمعة لاحقة
                        continue

def iter_liquidity_sweeps(df_15m, atr14, key_levels=None):
    """القديم (Sweep على Swing Low 15M) أولًا بلا أي تغيير، ثم Sweep على قيعان الفريمات الكبيرة (key_levels.py)."""
    yield from _iter_swing_sweeps(df_15m, atr14)
    if key_levels and getattr(Config, "KEY_LEVEL_SWEEP_ENABLED", True):
        from key_levels import iter_key_level_sweeps
        yield from iter_key_level_sweeps(df_15m, atr14, key_levels)
        
def find_liquidity_sweep(df_15m, atr14) -> dict | None:
    return next(iter_liquidity_sweeps(df_15m, atr14), None)
