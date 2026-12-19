"""
asset_quality.py
=================
الطبقة 2: جودة الأصل (Liquidity, Spread, Depth, Volume consistency).
Volume وحده ليس liquidity -> نتحقق من الأربعة معًا.
"""

from __future__ import annotations
import pandas as pd

from config import Config
from indicators import rolling_percentile


def estimate_execution_impact(asks: list, planned_usdt: float, mid_price: float) -> float:
    """
    يمشي على دفتر الأوامر (asks) حتى تمتلئ قيمة الصفقة المخططة planned_usdt،
    ويحسب متوسط سعر التنفيذ الموزون (VWAP للتنفيذ) مقارنة بمنتصف السعر (mid).
    يُرجع impact% (كلما زاد، كان التنفيذ أسوأ / السيولة أضعف).
    """
    remaining = planned_usdt
    cost = 0.0
    qty_filled = 0.0

    for price, qty in asks:
        level_value = price * qty
        take_value = min(remaining, level_value)
        if take_value <= 0:
            continue
        take_qty = take_value / price
        cost += take_value
        qty_filled += take_qty
        remaining -= take_value
        if remaining <= 1e-9:
            break

    if qty_filled == 0 or remaining > 1e-6:
        return float("inf")  # لا يوجد عمق كافٍ لتنفيذ الصفقة المخططة

    avg_fill_price = cost / qty_filled
    return (avg_fill_price - mid_price) / mid_price * 100.0


def check_asset_quality(
    symbol: str,
    quote_volume_24h: float,
    order_book: dict,
    daily_quote_volume_history: pd.Series | None,
    listing_age_days: float | None = None,
    tick_size: float | None = None,
) -> dict:
    """
    order_book: {"bids": [[price, qty], ...], "asks": [[price, qty], ...]}
    daily_quote_volume_history: سلسلة الحجم اليومي (بالـUSDT) لهذا الأصل لحساب الـpercentile.
    tick_size: أصغر خطوة سعرية الحقيقية للرمز (من Binance). إن لم تُمرَّر يبقى فحص السبريد صارمًا كما كان.
    """
    bids = order_book.get("bids") or []
    asks = order_book.get("asks") or []

    if not bids or not asks:
        return {
            "passed": False,
            "reason": "empty_order_book",
            "checks": {},
        }

    best_bid = bids[0][0]
    best_ask = asks[0][0]
    mid = (best_bid + best_ask) / 2.0
    spread_pct = (best_ask - best_bid) / mid * 100.0

    # السبريد بالـticks: tick واحد هو أصغر سبريد ممكن على الإطلاق. في العملات الرخيصة
    # (سعرها ~0.001) يساوي tick واحد ~0.10% فقط بسبب دقة السعر، لا بسبب ضعف السيولة.
    spread_ticks = None
    if tick_size and tick_size > 0:
        spread_ticks = (best_ask - best_bid) / tick_size

    impact_pct = estimate_execution_impact(asks, Config.PLANNED_TRADE_USDT, mid)

    if daily_quote_volume_history is not None and len(daily_quote_volume_history) >= 5:
        vol_percentile = rolling_percentile(
            daily_quote_volume_history, Config.ASSET_VOLUME_HISTORY_DAYS
        )
    else:
        vol_percentile = None

    not_newly_listed = True
    if listing_age_days is not None:
        not_newly_listed = listing_age_days >= Config.MIN_LISTING_AGE_DAYS

    spread_ok = spread_pct <= Config.MAX_SPREAD_PCT
    if not spread_ok and spread_ticks is not None and round(spread_ticks) <= 1:
        # سبريد = tick واحد بالضبط: يُقبل ما دام ضمن الحد الأعلى المنفصل (يبقى فحص العمق/الحجم كما هو)
        spread_ok = spread_pct <= Config.MAX_SPREAD_PCT_ONE_TICK

    checks = {
        "quote_volume_ok": quote_volume_24h >= Config.MIN_QUOTE_VOLUME_24H,
        "spread_ok": spread_ok,
        "depth_ok": impact_pct <= Config.MAX_EXECUTION_IMPACT_PCT,
        "volume_percentile_ok": (vol_percentile is None) or (vol_percentile >= Config.MIN_VOLUME_PERCENTILE),
        "not_newly_listed": not_newly_listed,
        "not_blacklisted": symbol not in Config.BLACKLIST,
    }
    passed = all(checks.values())

    return {
        "passed": passed,
        "spread_pct": spread_pct,
        "spread_ticks": spread_ticks,
        "impact_pct": impact_pct,
        "volume_percentile": vol_percentile,
        "quote_volume_24h": quote_volume_24h,
        "checks": checks,
    }
