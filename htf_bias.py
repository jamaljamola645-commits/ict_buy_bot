"""
htf_bias.py
===========
الطبقة 3: التحيز على الفريم الأعلى (4H).

مهم: الاتجاه (Trend) هو الـHard Gate. أما RSI 45-68 فهو "contextual filter"
يدخل في التسجيل (Quality Score) فقط ولا يمنع الصفقة بمفرده -- هذا مطابق
لنص الاستراتيجية الأصلي الذي ينص صراحة: "Trend = mandatory, RSI = contextual filter".
"""

from __future__ import annotations
from config import Config
from indicators import ema, rsi


def check_htf_bias(df_4h) -> dict:
    close = df_4h["close"]
    ema_fast = ema(close, Config.HTF_EMA_FAST)
    ema_slow = ema(close, Config.HTF_EMA_SLOW)
    rsi14 = rsi(close, Config.HTF_RSI_PERIOD)

    trend_ok = bool(
        close.iloc[-1] > ema_slow.iloc[-1]
        and ema_fast.iloc[-1] > ema_slow.iloc[-1]
    )
    slope_up = bool((ema_fast.iloc[-1] - ema_fast.iloc[-2]) > 0)

    rsi_val = float(rsi14.iloc[-1]) if rsi14.iloc[-1] == rsi14.iloc[-1] else None
    rsi_in_sweet_range = (
        rsi_val is not None and Config.HTF_RSI_MIN <= rsi_val <= Config.HTF_RSI_MAX
    )

    return {
        "passed": trend_ok,          # Hard Gate
        "trend_ok": trend_ok,
        "rsi_value": rsi_val,
        "rsi_in_sweet_range": rsi_in_sweet_range,  # Scoring only
        "slope_up": slope_up,    # أضفه داخل القاموس الراجع
    }
