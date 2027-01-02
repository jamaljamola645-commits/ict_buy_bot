"""
exchange_client.py
===================
غلاف حول ccxt للتعامل مع Binance، مُحصّن ضد:

  1) استدعاء Futures (fapi.binance.com) بالخطأ أثناء load_markets() رغم أن
     البوت يستخدم Spot فقط. السبب الحقيقي: ضبط options.defaultType='spot'
     وحده لا يمنع load_markets() من محاولة تحميل أنواع أسواق أخرى (futures/
     margin) في بعض إصدارات ccxt -- الحل الفعلي هو تقييد options.fetchMarkets
     لتشمل 'spot' فقط صراحة.
  2) الحظر (HTTP 418) الناتج عن تجاوز حدود الطلبات: بمجرد رصد 418/429، يدخل
     العميل في "فترة تهدئة إجبارية" (Backoff) يرفض خلالها أي طلب جديد فورًا،
     بدل الاستمرار بالمحاولة وتمديد مدة الحظر أكثر.
  3) تكرار طلبات لا داعي لها: عمر إدراج نفس الرمز (listing age) يُخزَّن مؤقتًا
     (cache) طوال عمر تشغيل العملية، فلا يُطلب أكثر من مرة واحدة لكل رمز.
  4) الاعتماد على شمعة غير مكتملة (لم تُغلق بعد): fetch_ohlcv_df() تستبعد
     دومًا الشمعة الجارية حاليًا عبر مقارنة زمنية فعلية، فلا يُبنى أي تحليل
     (Sweep/Displacement/FVG-OB-OTE/Rejection Wick/Micro MSS...) على شكل شمعة
     قد يتغيّر أو يختفي بالكامل قبل إغلاقها الفعلي.
"""

from __future__ import annotations
import logging
import re
import time
import pandas as pd
import ccxt

from config import Config

log = logging.getLogger("ICT-Buy-Bot.exchange")

# مدة التهدئة الإجبارية بعد رصد حظر/تقييد من Binance (ثانية).
# يمكن ضبطها من config.py عبر إضافة: RATE_LIMIT_BACKOFF_SECONDS = 600
# وإلا تُستخدم القيمة الافتراضية أدناه تلقائيًا (لا حاجة لتعديل config.py).
DEFAULT_RATE_LIMIT_BACKOFF_SECONDS = 600


class ExchangeBackoffError(Exception):
    """
    يُرفع عندما يكون العميل داخل فترة تهدئة إجبارية بعد حظر/تقييد من Binance.
    يجب على main.py التقاطها والنوم لفترة أطول من الدورة العادية، وليس تجاهلها.
    """
    def __init__(self, remaining_seconds: float):
        self.remaining_seconds = remaining_seconds
        super().__init__(f"في فترة تهدئة بعد حظر Binance -- تبقّى {remaining_seconds:.0f} ثانية")


class ExchangeClient:
    def __init__(self):
        params = {
            "enableRateLimit": True,
            "options": {
                # === السطران الحاسمان لمنع أي اتصال بـ Futures نهائيًا ===
                "defaultType": "spot",        # يحدد نوع السوق الافتراضي للعمليات
                "fetchMarkets": ["spot"],     # يمنع load_markets() من محاولة تحميل
                                               # أسواق futures/margin تلقائيًا (هذا
                                               # هو مصدر طلبات fapi.binance.com غالبًا)
                "adjustForTimeDifference": True,
                "warnOnFetchOpenOrdersWithoutSymbol": False,
            },
        }
        if Config.BINANCE_API_KEY and Config.BINANCE_API_SECRET:
            params["apiKey"] = Config.BINANCE_API_KEY
            params["secret"] = Config.BINANCE_API_SECRET

        self.exchange = ccxt.binance(params)
        # تأكيد إضافي مباشرة على الكائن (وليس فقط عبر params عند الإنشاء) --
        # حماية مضاعفة في حال قام أي كود لاحق بتعديل options عن طريق الخطأ.
        self.exchange.options["defaultType"] = "spot"
        self.exchange.options["fetchMarkets"] = ["spot"]

        self._markets = None
        self._banned_until = 0.0
        self._listing_age_cache: dict[str, float | None] = {}
        self._last_tickers: dict = {}
        self._ohlcv_cache: dict = {}      # (symbol, tf, limit) -> (df, open_ms لآخر شمعة مغلقة)
        self._weight_logged_at = 0.0
        self._backoff_seconds = getattr(
            Config, "RATE_LIMIT_BACKOFF_SECONDS", DEFAULT_RATE_LIMIT_BACKOFF_SECONDS
        )

    # ------------------------------------------------------------------
    # بوابة حماية موحّدة لكل طلب شبكة (Ban Guard)
    # ------------------------------------------------------------------
    def _check_ban(self) -> None:
        remaining = self._banned_until - time.time()
        if remaining > 0:
            raise ExchangeBackoffError(remaining)

    def _register_ban(self, error: Exception) -> None:
        until = time.time() + self._backoff_seconds
        m = re.search(r"banned until (\d{13})", str(error))
        if m:   # ننتظر حتى نهاية الحظر الفعلية التي أعلنتها Binance
            until = max(until, int(m.group(1)) / 1000 + 5)
        self._banned_until = until
        log.error(
            f"🚫 تم رصد حظر/تقييد من Binance ({error}) -- وزن الدقيقة: {self._used_weight()} -- "
            f"إيقاف كل الطلبات لمدة {until - time.time():.0f} ثانية."
        )

    def _used_weight(self):
        """وزن الطلبات المستهلك على هذا الـIP في الدقيقة الحالية كما تعلنه Binance (None إن لم يُعرف)."""
        headers = getattr(self.exchange, "last_response_headers", None) or {}
        for k, v in headers.items():
            if k.lower() == "x-mbx-used-weight-1m":
                return int(v)
        return None

    def _log_weight(self) -> None:
        w = self._used_weight()
        now = time.time()
        if w is not None and (now - self._weight_logged_at > 300 or (w > 3000 and now - self._weight_logged_at > 20)):
            self._weight_logged_at = now
            log.info(f"⚖️ وزن Binance المستهلك على هذا الـIP: {w}/6000 في الدقيقة")

    def _request(self, fn, *args, **kwargs):
        """
        يُنفّذ أي استدعاء ccxt عبر بوابة موحّدة: يرفض الطلب فورًا (بدون اتصال
        فعلي) أثناء فترة الحظر، ويُفعّل فترة تهدئة تلقائيًا عند رصد 418/429
        أو أي رسالة خطأ تدل على حظر/تقييد.
        """
        self._check_ban()
        try:
            result = fn(*args, **kwargs)
            self._log_weight()
            return result
        except (ccxt.DDoSProtection, ccxt.RateLimitExceeded, ccxt.ExchangeNotAvailable) as e:
            self._register_ban(e)
            raise
        except ccxt.ExchangeError as e:
            msg = str(e)
            if "418" in msg or "429" in msg or "banned" in msg.lower() or "too many requests" in msg.lower():
                self._register_ban(e)
            raise

    # ------------------------------------------------------------------
    # Markets / Universe
    # ------------------------------------------------------------------
    def load_markets(self):
        """يُحمَّل مرة واحدة فقط طوال عمر تشغيل العملية (مُخزَّن في self._markets)."""
        if self._markets is None:
            self._markets = self._request(self.exchange.load_markets)
        return self._markets

    def fetch_ohlcv_df(self, symbol: str, timeframe: str, limit: int = 300) -> pd.DataFrame:
        """
        يجلب `limit` شمعة مغلقة فقط (Closed Candles) -- الشمعة الجارية حاليًا
        (لم تُغلق بعد) تُستبعد دومًا عبر مقارنة زمنية فعلية، وليس تخمينًا. كل
        منطق التحليل في البوت (Sweep/Displacement/FVG-OB-OTE/Rejection Wick/
        Micro MSS...) يفترض أن آخر شمعة في البيانات نهائية الشكل؛ الاعتماد
        على شمعة غير مكتملة قد يُنتج إشارة تختفي فور تغيّر شكلها قبل إغلاقها.

        الآلية: نطلب شمعة إضافية واحدة (limit+1)، ثم نتحقق زمنيًا (عبر
        parse_timeframe + الوقت الحالي) هل آخر شمعة أُغلقت فعليًا؛ إن لم تكن
        مُغلقة نستبعدها، ثم نُبقي فقط أحدث `limit` شمعة مغلقة -- فلا يتغيّر
        حجم البيانات الذي تعتمد عليه بقية الحسابات (EMA/ATR/نوافذ البحث) بغض
        النظر عن توقيت لحظة الطلب.
        """
        # لا طلب جديد ما دامت لم تُغلق شمعة جديدة منذ آخر جلب
        key = (symbol, timeframe, limit)
        cached = self._ohlcv_cache.get(key)
        if cached and self.exchange.milliseconds() < cached[1] + 2 * self.exchange.parse_timeframe(timeframe) * 1000:
            return cached[0].copy()

        raw = self._request(self.exchange.fetch_ohlcv, symbol, timeframe=timeframe, limit=limit + 1)

        if raw:
            timeframe_ms = self.exchange.parse_timeframe(timeframe) * 1000
            now_ms = self.exchange.milliseconds()
            last_open_ms = raw[-1][0]
            if now_ms < last_open_ms + timeframe_ms:
                raw = raw[:-1]  # الشمعة الأخيرة لم تُغلق بعد -- استبعدها

        raw = raw[-limit:]  # الإبقاء على أحدث `limit` شمعة مغلقة فقط، مهما كان توقيت الطلب

        df = pd.DataFrame(raw, columns=["timestamp", "open", "high", "low", "close", "volume"])
        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")
        df = df.set_index("timestamp")
        if raw:
            self._ohlcv_cache[key] = (df.copy(), raw[-1][0])
        return df

    def get_last_price(self, symbol: str) -> float | None:
        """آخر سعر من آخر fetch_tickers (بلا أي طلب شبكة إضافي)."""
        t = self._last_tickers.get(symbol) or {}
        p = t.get("last") or t.get("close")
        return float(p) if p else None

    def fetch_ohlcv_raw_df(self, symbol: str, timeframe: str, limit: int = 200) -> pd.DataFrame:
        """شموع خام تشمل الشمعة الجارية -- لمستويات الفريمات الكبيرة (key_levels.py تحدد الإغلاق بنفسها)."""
        raw = self._request(self.exchange.fetch_ohlcv, symbol, timeframe=timeframe, limit=limit)
        df = pd.DataFrame(raw, columns=["timestamp", "open", "high", "low", "close", "volume"])
        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")
        return df.set_index("timestamp")
      
    def fetch_order_book(self, symbol: str, limit: int = 50) -> dict:
        return self._request(self.exchange.fetch_order_book, symbol, limit=limit)

    def fetch_ticker(self, symbol: str) -> dict:
        return self._request(self.exchange.fetch_ticker, symbol)

    def fetch_tickers(self) -> dict:
        return self._request(self.exchange.fetch_tickers)

    def get_usdt_spot_universe(self, min_quote_volume: float | None = None) -> list[str]:
        """
        يُرجع قائمة رموز USDT (spot) التي يتجاوز حجم تداولها 24H الحد الأدنى.
        طلب شبكة واحد فقط (fetch_tickers مُجمَّع لكل الرموز دفعة واحدة) +
        load_markets المُخزَّن مسبقًا -- لا يوجد أي طلب منفصل لكل رمز هنا.
        """
        min_quote_volume = min_quote_volume or Config.MIN_QUOTE_VOLUME_24H
        markets = self.load_markets()
        try:
            tickers = self.fetch_tickers()
            self._last_tickers = tickers
        except ExchangeBackoffError:
            raise
        except Exception as e:
            log.warning(f"fetch_tickers فشل: {e}")
            tickers = {}

        universe = []
        for symbol, market in markets.items():
            if not market.get("spot"):
                continue
            if market.get("quote") != "USDT":
                continue

            excluded = getattr(Config, "EXCLUDED_BASE_ASSETS", set())
            if market.get("base") in excluded:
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

    def get_price_tick(self, symbol: str) -> float | None:
        """
        أصغر خطوة سعرية حقيقية للرمز (tick size) من بيانات Binance المُحمَّلة مسبقًا
        (load_markets المُخزَّن -- بلا أي طلب شبكة إضافي). يُرجع None إن تعذّر تحديدها.
        """
        try:
            market = self.load_markets().get(symbol) or {}
            # 1) الأدق: فلتر PRICE_FILTER الخام من Binance
            for f in (market.get("info") or {}).get("filters") or []:
                if f.get("filterType") == "PRICE_FILTER":
                    tick = float(f.get("tickSize") or 0)
                    if tick > 0:
                        return tick
            # 2) بديل: precision["price"] -- tick size مباشرة في وضع TICK_SIZE،
            #    أو عدد خانات عشرية في وضع DECIMAL_PLACES
            prec = (market.get("precision") or {}).get("price")
            if prec:
                prec = float(prec)
                if getattr(self.exchange, "precisionMode", None) == ccxt.TICK_SIZE or prec < 1:
                    return prec if prec > 0 else None
                return 10.0 ** (-int(prec))
        except ExchangeBackoffError:
            raise
        except Exception as e:
            log.warning(f"{symbol}: تعذّر تحديد tick size: {e}")
        return None

    def get_listing_age_days(self, symbol: str) -> float | None:
        """
        تقدير عمر الإدراج، مع كاش دائم لعمر تشغيل العملية -- عمر الإدراج لا
        يتغيّر عمليًا بين دورة وأخرى، فلا داعي لطلبه أكثر من مرة واحدة لكل رمز.
        """
        if symbol in self._listing_age_cache:
            return self._listing_age_cache[symbol]
        try:
            raw = self._request(self.exchange.fetch_ohlcv, symbol, timeframe="1d", limit=1, since=0)
            if not raw:
                self._listing_age_cache[symbol] = None
                return None
            first_ts = raw[0][0]
            age_days = (pd.Timestamp.utcnow().value // 10**6 - first_ts) / (1000 * 60 * 60 * 24)
            age_days = float(age_days)
            self._listing_age_cache[symbol] = age_days
            return age_days
        except ExchangeBackoffError:
            raise
        except Exception:
            self._listing_age_cache[symbol] = None
            return None

    # ------------------------------------------------------------------
    # CVD / Delta (لتأكيد الدخول -- انظر entry_engine._detect_cvd_confirmation)
    # ------------------------------------------------------------------
    def fetch_last_candle_delta(self, symbol: str, timeframe: str) -> dict | None:
        """
        يجلب بيانات الشمعة المغلقة الأخيرة فقط مع Taker Buy/Sell Volume عبر
        استدعاء raw إلى /api/v3/klines مباشرة (نفس البيانات ونفس تكلفة الطلب
        التي يستخدمها fetch_ohlcv_df()، لكن مع استبقاء عمودين إضافيين
        taker buy base/quote volume لا تُبقيهما الواجهة الموحَّدة في ccxt).

        يُرجع None بأمان عند أي فشل (تغيّر شكل استجابة Binance مستقبلًا، رمز
        غير مدعوم، إلخ) -- عندها يعتمد تأكيد الدخول على Rejection Wick / Micro
        MSS فقط لتلك الدورة، دون أي كسر لبقية البوت.
        """
        market_id = symbol.replace("/", "")  # "BTC/USDT" -> "BTCUSDT" (تنسيق Binance الخام)
        try:
            raw = self._request(
                self.exchange.publicGetKlines,
                {"symbol": market_id, "interval": timeframe, "limit": 3},
            )
        except ExchangeBackoffError:
            raise
        except Exception as e:
            log.debug(f"{symbol}: فشل جلب بيانات CVD الخام ({e}) -- سيُتجاوز تأكيد CVD هذه الدورة.")
            return None

        if not raw:
            return None

        try:
            timeframe_ms = self.exchange.parse_timeframe(timeframe) * 1000
            now_ms = self.exchange.milliseconds()
            last = raw[-1]
            last_open_ms = int(last[0])
            if now_ms < last_open_ms + timeframe_ms:
                # الشمعة الأخيرة لم تُغلق بعد -- استخدم ما قبلها (نفس فلسفة
                # fetch_ohlcv_df: لا نبني أي تحليل على شمعة غير مكتملة).
                if len(raw) < 2:
                    return None
                last = raw[-2]

            total_volume = float(last[5])
            taker_buy_volume = float(last[9])
        except (IndexError, ValueError, TypeError) as e:
            log.debug(f"{symbol}: شكل استجابة CVD غير متوقع ({e})")
            return None

        taker_sell_volume = max(total_volume - taker_buy_volume, 0.0)
        delta = taker_buy_volume - taker_sell_volume
        delta_ratio = (delta / total_volume) if total_volume > 0 else 0.0

        return {
            "total_volume": total_volume,
            "taker_buy_volume": taker_buy_volume,
            "taker_sell_volume": taker_sell_volume,
            "delta": delta,
            "delta_ratio": delta_ratio,
        }
