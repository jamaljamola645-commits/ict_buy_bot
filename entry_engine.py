"""
entry_engine.py
================
الطبقة 8-9: إدارة الـ"Pending Setup" عبر دورات الفحص المتتالية.

بما أن الاستراتيجية تنتظر retracement قد يحدث بعد عدة شموع من اكتشاف الـFVG،
هذا الملف يوفر:
  - create_pending_setup(): إنشاء setup جديد بعد اكتشاف sweep+displacement+FVG.
  - evaluate_pending_setup(): يُستدعى مرة واحدة لكل شمعة 15M جديدة مغلقة، ويقرر:
        TRIGGER  -> السعر دخل الـFVG عند نسبة الدخول المحددة (وتأكيد الزخم إن كان hard).
        CANCEL   -> إغلاق شمعة كامل تحت الـFVG، أو انكسار سويعة الـsweep.
        EXPIRE   -> لم يحدث retracement خلال عدد الشموع المسموح.
        WAIT     -> لا شيء بعد، استمر بالانتظار.
"""

from __future__ import annotations
from config import Config
from state_store import PendingSetup
from risk_engine import compute_stop_loss


def create_pending_setup(symbol: str, sweep: dict, fvg: dict, atr_val: float, now_ts: float) -> PendingSetup:
    fvg_low = fvg["fvg_low"]
    fvg_high = fvg["fvg_high"]
    entry_price = fvg_low + Config.ENTRY_FVG_RATIO * (fvg_high - fvg_low)
    sl = compute_stop_loss(sweep["sweep_low"], atr_val)

    return PendingSetup(
        symbol=symbol,
        swing_low=sweep["swing_low"],
        sweep_low=sweep["sweep_low"],
        fvg_low=fvg_low,
        fvg_high=fvg_high,
        entry_price=entry_price,
        sl=sl,
        atr_at_detection=atr_val,
        created_at_ts=now_ts,
        expires_after_candles=Config.SETUP_EXPIRY_CANDLES,
    )


def evaluate_pending_setup(setup: PendingSetup, df_15m, rsi14, ema_fast_series, ema_slow_series) -> dict:
    """
    يُستدعى مرة واحدة لكل شمعة 15M جديدة مغلقة على نفس الرمز.
    يُرجع dict: {"action": "TRIGGER"|"CANCEL"|"EXPIRE"|"WAIT", "reason": str, "confirmation": dict|None}
    """
    last_close = float(df_15m["close"].iloc[-1])
    last_low = float(df_15m["low"].iloc[-1])

    setup.candles_waited += 1

    # 1) إبطال: إغلاق شمعة كامل تحت الحافة السفلى للـFVG
    if Config.CANCEL_ON_FULL_CLOSE_BELOW_FVG and last_close < setup.fvg_low:
        return {"action": "CANCEL", "reason": "close_below_fvg", "confirmation": None}

    # 2) إبطال: انكسار قاع الـsweep نفسه (الفرضية لم تعد صالحة)
    if Config.CANCEL_ON_SWEEP_LOW_INVALIDATED and last_close < setup.sweep_low:
        return {"action": "CANCEL", "reason": "sweep_low_invalidated", "confirmation": None}

    # 3) هل دخل السعر منطقة الدخول (نسبة الـFVG المحددة)؟
    touched_entry = last_low <= setup.entry_price

    if touched_entry:
        rsi_val = float(rsi14.iloc[-1]) if rsi14.iloc[-1] == rsi14.iloc[-1] else None
        rsi_prev = float(rsi14.iloc[-2]) if len(rsi14) > 1 and rsi14.iloc[-2] == rsi14.iloc[-2] else None
        rsi_rising = (rsi_val is not None and rsi_prev is not None and rsi_val > rsi_prev)
        rsi_ok = rsi_val is not None and rsi_val >= Config.CONFIRM_RSI_MIN
        ema_ok = float(ema_fast_series.iloc[-1]) > float(ema_slow_series.iloc[-1])

        confirmation = {
            "rsi_value": rsi_val,
            "rsi_rising": rsi_rising,
            "rsi_ok": rsi_ok,
            "ema_fast_gt_slow": ema_ok,
        }

        momentum_confirmed = (rsi_ok and rsi_rising and ema_ok)

        if Config.REQUIRE_MOMENTUM_CONFIRMATION_HARD and not momentum_confirmed:
            # ننتظر شمعة أخرى ضمن نافذة الصلاحية علّ الزخم يتأكد
            if setup.candles_waited >= setup.expires_after_candles:
                return {"action": "EXPIRE", "reason": "momentum_not_confirmed_before_expiry", "confirmation": confirmation}
            return {"action": "WAIT", "reason": "waiting_momentum_confirmation", "confirmation": confirmation}

        return {"action": "TRIGGER", "reason": "retracement_reached", "confirmation": confirmation}

    # 4) انتهاء الصلاحية بدون retracement
    if setup.candles_waited >= setup.expires_after_candles:
        return {"action": "EXPIRE", "reason": "no_retracement_before_expiry", "confirmation": None}

    return {"action": "WAIT", "reason": "waiting_retracement", "confirmation": None}
