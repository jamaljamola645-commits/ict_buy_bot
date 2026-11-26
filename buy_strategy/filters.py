"""
buy_strategy/filters.py
=======================
فلاتر الأهلية قبل أي إشارة: استبعاد الرموز غير المناسبة (مستقرة/مرفوعة)، السيولة والسبريد، جودة البيانات.
كل الحدود من BuyConfig (قابلة للتعديل). لا يُخمَّن شيء عند نقص البيانات: يُرفض مع سبب واضح.
"""

from __future__ import annotations

from . import ta


def split_symbol(symbol: str) -> tuple[str, str]:
    base, _, quote = str(symbol).partition("/")
    return base.upper(), quote.split(":")[0].upper()


def is_leveraged_token(base: str, universe_bases: set, suffixes=("UP", "DOWN", "BULL", "BEAR")) -> bool:
    """رمز مرفوع مثل BTCUP: ينتهي بلاحقة ويوجد أصله (BTC) في الـuniverse. JUP لا يُستبعد لأن J ليست في القائمة."""
    for suf in suffixes:
        if base.endswith(suf) and len(base) > len(suf) and base[: -len(suf)] in universe_bases:
            return True
    return False


def symbol_eligible(symbol: str, universe_bases: set, cfg) -> tuple[bool, str]:
    base, quote = split_symbol(symbol)
    if quote != "USDT":
        return False, "quote_not_usdt"
    if base in cfg.EXCLUDED_BASES:
        return False, "excluded_base"
    if is_leveraged_token(base, universe_bases, cfg.LEVERAGED_SUFFIXES):
        return False, "leveraged_token"
    return True, "ok"


def _spread_from_book(order_book) -> float | None:
    try:
        bid = float(order_book["bids"][0][0])
        ask = float(order_book["asks"][0][0])
    except Exception:
        return None
    return (ask - bid) / ((ask + bid) / 2.0) * 100.0 if bid > 0 and ask >= bid else None


def check_liquidity(ticker: dict | None, cfg, order_book=None) -> tuple[bool, str, dict]:
    """
    يعتمد على قيمة التداول 24H (quoteVolume) والسبريد (bid/ask من الـticker، أو دفتر الأوامر كبديل).
    إن تعذّر معرفة أحدهما => رفض (لا تخمين).
    """
    info: dict = {}
    if not isinstance(ticker, dict):
        return False, "ticker_unavailable", info
    qv = ticker.get("quoteVolume")
    if not ta.finite(qv):
        return False, "quote_volume_unavailable", info
    info["quote_volume_24h"] = float(qv)
    if qv < cfg.MIN_QUOTE_VOLUME_24H:
        return False, f"low_liquidity:{qv:.0f}<{cfg.MIN_QUOTE_VOLUME_24H:.0f}", info

    spread = None
    bid, ask = ticker.get("bid"), ticker.get("ask")
    if ta.finite(bid) and ta.finite(ask) and bid > 0 and ask >= bid:
        spread = (ask - bid) / ((ask + bid) / 2.0) * 100.0
    if spread is None and order_book is not None:
        spread = _spread_from_book(order_book)
    if spread is None:
        return False, "spread_unavailable", info
    info["spread_pct"] = float(spread)
    if spread > cfg.MAX_SPREAD_PCT:
        return False, f"high_spread:{spread:.3f}>{cfg.MAX_SPREAD_PCT}", info
    last = ticker.get("last")
    info["last"] = float(last) if ta.finite(last) else None
    return True, "ok", info


def liquidity_score(info: dict, cfg) -> float:
    """0..1: نصف للحجم (يبلغ 1 عند 5× الحد الأدنى) ونصف للسبريد (1 عند صفر، 0 عند الحد الأقصى)."""
    qv = info.get("quote_volume_24h", 0.0)
    sp = info.get("spread_pct", cfg.MAX_SPREAD_PCT)
    vol_part = min(1.0, qv / (5.0 * cfg.MIN_QUOTE_VOLUME_24H)) if cfg.MIN_QUOTE_VOLUME_24H > 0 else 1.0
    spr_part = max(0.0, 1.0 - sp / cfg.MAX_SPREAD_PCT) if cfg.MAX_SPREAD_PCT > 0 else 1.0
    return 0.5 * vol_part + 0.5 * spr_part


def check_data_quality(df15, df1h, df4h, cfg) -> tuple[bool, str]:
    for name, df, n, tf in (("15m", df15, cfg.MIN_15M, 15), ("1h", df1h, cfg.MIN_1H, 60), ("4h", df4h, cfg.MIN_4H, 240)):
        ok, why = ta.validate_ohlcv(df, n, tf)
        if not ok:
            return False, f"data_quality_{name}:{why}"
    return True, "ok"
