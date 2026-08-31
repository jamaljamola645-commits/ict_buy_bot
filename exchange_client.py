"""
exchange_client.py
===================
غلاف بسيط حول ccxt للتعامل مع Binance: جلب الشموع (OHLCV)، دفتر الأوامر،
والتيكرز 24H، وبناء عالم (universe) أزواج USDT بحسب حجم التداول.
"""

from __future__ import annotations
import logging
import pandas as pd
import ccxt

from config import Config

log = logging.getLogger("ICT-Buy-Bot.exchange")


class ExchangeClient:
    def __init__(self):
        params = {
            "enableRateLimit": True,
            "options": {
                "defaultType": "spot"  # ← إلزامي لتجنب محاولة الاتصال بـ dapi.binance.com (Futures)
            }
        }
        if Config.BINANCE_API_KEY and Config.BINANCE_API_SECRET:
            params["apiKey"] = Config.BINANCE_API_KEY
            params["secret"] = Config.BINANCE_API_SECRET
        self.exchange = ccxt.binance(params)
        self._markets = None

    def load_markets(self):
        if self._markets is None:
            self._markets = self.exchange.load_markets()
        return self._markets

    def fetch_ohlcv_df(self, symbol: str, timeframe: str, limit: int = 300) -> pd.DataFrame:
        raw = self.exchange.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit)
        df = pd.DataFrame(raw, columns=["timestamp", "open", "high", "low", "close", "volume"])
        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")
        df = df.set_index("timestamp")
        return df

    def fetch_order_book(self, symbol: str, limit: int = 50) -> dict:
        return self.exchange.fetch_order_book(symbol, limit=limit)

    def fetch_ticker(self, symbol: str) -> dict:
        return self.exchange.fetch_ticker(symbol)

    def fetch_tickers(self) -> dict:
        return self.exchange.fetch_tickers()

    def get_usdt_spot_universe(self, min_quote_volume: float | None = None) -> list[str]:
        """
        يُرجع قائمة رموز USDT (spot) التي يتجاوز حجم تداولها 24H الحد الأدنى.
        هذا فلتر أولي سريع فقط -- فحص جودة الأصل الكامل (check_asset_quality)
        يحدث لاحقًا لكل رمز على حدة.
        """
        min_quote_volume = min_quote_volume or Config.MIN_QUOTE_VOLUME_24H
        markets = self.load_markets()
        try:
            tickers = self.fetch_tickers()
        except Exception as e:
            log.warning(f"fetch_tickers failed, falling back to per-symbol fetch: {e}")
            tickers = {}

        universe = []
        for symbol, market in markets.items():
            if not market.get("spot"):
                continue
            if market.get("quote") != "USDT":
                continue
            if not market.get("active", True):
                continue
            ticker = tickers.get(symbol)
            if ticker is None:
                continue
            qv = ticker.get("quoteVolume") or 0
            if qv >= min_quote_volume:
                universe.append(symbol)
        return universe

    def get_listing_age_days(self, symbol: str) -> float | None:
        """تقدير عمر الإدراج عبر أول شمعة يومية متاحة (best-effort، قد يفشل لبعض الرموز)."""
        try:
            raw = self.exchange.fetch_ohlcv(symbol, timeframe="1d", limit=1, since=0)
            if not raw:
                return None
            first_ts = raw[0][0]
            age_days = (pd.Timestamp.utcnow().value // 10**6 - first_ts) / (1000 * 60 * 60 * 24)
            return float(age_days)
        except Exception:
            return None