"""
market_breadth.py
==================
الطبقة 1: قوة السوق العامة (Market Breadth) بدل الاعتماد على BTC وحده.
"""

from __future__ import annotations
from config import Config
from indicators import ema


def compute_market_breadth(universe_4h_data: dict) -> dict:
    """
    universe_4h_data: {symbol: DataFrame(OHLCV على 4H)}
    يحسب % الأصول التي إغلاقها فوق EMA200 على فريم 4H.
    """
    total = 0
    above = 0
    for symbol, df in universe_4h_data.items():
        if df is None or len(df) < Config.BREADTH_EMA_PERIOD:
            continue
        e = ema(df["close"], Config.BREADTH_EMA_PERIOD)
        if e.iloc[-1] != e.iloc[-1]:  # NaN check
            continue
        total += 1
        if df["close"].iloc[-1] > e.iloc[-1]:
            above += 1

    breadth_pct = (above / total * 100.0) if total > 0 else 0.0

    if breadth_pct >= Config.BREADTH_STRONG_MIN:
        status = "STRONG"
    elif breadth_pct >= Config.BREADTH_WEAK_MIN:
        status = "MODERATE_HIGH_QUALITY_ONLY"
    else:
        status = "WEAK"

    return {
        "breadth_pct": breadth_pct,
        "status": status,
        "sample_size": total,
        "above_count": above,
    }
