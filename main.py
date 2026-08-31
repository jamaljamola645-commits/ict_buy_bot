"""
main.py
=======
حلقة التشغيل الحية (Live Loop) التي تربط كل الطبقات:

  كل دورة فحص (scan cycle):
    0) BTC Regime           -> إذا SHOCK أو regime غير مقبول: NO NEW LONGS هذه الدورة.
    1) Market Breadth       -> إذا < 40%: NO NEW LONGS هذه الدورة.
    2) تحديث الـPending Setups الحالية (retracement / cancel / expire).
    3) مسح رموز جديدة (asset quality -> HTF bias -> sweep -> displacement -> FVG)
       وإنشاء pending setups جديدة عند العثور على واحدة.
    4) عند TRIGGER لأي pending setup: بناء الإشارة النهائية (SL/TP/RR/EV/Score)
       وإرسالها عبر Telegram إذا اجتازت كل الـHard Gates.

تشغيل: python3 main.py
متطلبات البيئة: انظر .env.example
"""

from __future__ import annotations
import logging
import time
import os
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler

from config import Config
from exchange_client import ExchangeClient
from telegram_notifier import TelegramNotifier
from state_store import StateStore
from indicators import ema, rsi, atr
from market_regime import compute_btc_regime
from market_breadth import compute_market_breadth
from asset_quality import check_asset_quality
from htf_bias import check_htf_bias
from signal_engine import scan_symbol_for_new_setup, build_signal
from entry_engine import create_pending_setup, evaluate_pending_setup

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("ICT-Buy-Bot")


# ================================================================
# 1. خادم HTTP للـ Health Check (لكي يعمل البوت كـ Web Service على Render)
# ================================================================
PORT = int(os.environ.get("PORT", 10000))

class HealthHandler(BaseHTTPRequestHandler):
    """معالج بسيط يرد بـ OK للتحقق من صحة الخدمة (Health Check)."""
    def do_GET(self):
        if self.path == "/" or self.path == "/health":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"OK")
        else:
            self.send_response(404)
            self.end_headers()

def run_health_server():
    """تشغيل خادم HTTP في خلفية البوت لاستقبال طلبات الصحة."""
    server = HTTPServer(("0.0.0.0", PORT), HealthHandler)
    log.info(f"✅ Health check server running on port {PORT}")
    server.serve_forever()

# تشغيل الخادم في خيط منفصل (daemon=True يعني ينتهي تلقائياً إذا انتهى البرنامج الرئيسي)
health_thread = threading.Thread(target=run_health_server, daemon=True)
health_thread.start()


# ================================================================
# 2. دوال البوت الأساسية
# ================================================================

def update_pending_setups(exchange, state, notifier, regime, breadth, df_15m_cache) -> None:
    """يمرّ على كل الـpending setups الحالية ويقرر: TRIGGER / CANCEL / EXPIRE / WAIT."""
    for symbol, setup in state.all_pending_setups().items():
        try:
            df_15m = df_15m_cache.get(symbol)
            if df_15m is None:
                df_15m = exchange.fetch_ohlcv_df(symbol, "15m", limit=Config.SWEEP_SWING_LOOKBACK + 60)
                df_15m_cache[symbol] = df_15m

            rsi14 = rsi(df_15m["close"], Config.HTF_RSI_PERIOD)
            ema_fast = ema(df_15m["close"], Config.CONFIRM_EMA_FAST)
            ema_slow = ema(df_15m["close"], Config.CONFIRM_EMA_SLOW)

            result = evaluate_pending_setup(setup, df_15m, rsi14, ema_fast, ema_slow)

            if result["action"] == "WAIT":
                state.update_pending_setup(setup)
                continue

            if result["action"] in ("CANCEL", "EXPIRE"):
                log.info(f"{symbol}: setup {result['action']} ({result['reason']})")
                state.remove_pending_setup(symbol)
                continue

            if result["action"] == "TRIGGER":
                log.info(f"{symbol}: retracement reached -> بناء الإشارة النهائية")
                atr14 = atr(df_15m, 14)
                df_4h = exchange.fetch_ohlcv_df(symbol, "4h", limit=Config.HTF_4H_CANDLES)
                htf = check_htf_bias(df_4h)

                order_book = exchange.fetch_order_book(symbol)
                ticker = exchange.fetch_ticker(symbol)
                aq = check_asset_quality(
                    symbol,
                    quote_volume_24h=ticker.get("quoteVolume") or 0,
                    order_book=order_book,
                    daily_quote_volume_history=None,
                    listing_age_days=exchange.get_listing_age_days(symbol),
                )

                sweep = {"swing_low": setup.swing_low, "sweep_low": setup.sweep_low, "penetration_atr": None}
                # نعيد استخراج تفاصيل sweep/displacement/fvg الأصلية عبر إعادة المسح على نفس البيانات
                # (لضمان تطابق الأرقام المستخدمة في التسجيل مع تلك المخزّنة وقت الاكتشاف)
                detection = scan_symbol_for_new_setup(df_15m)
                sweep_full = detection["sweep"] if detection else sweep
                displacement_full = detection["displacement"] if detection else {"body_atr_ratio": 0}
                fvg_full = detection["fvg"] if detection else {"fresh": True, "fvg_low": setup.fvg_low, "fvg_high": setup.fvg_high}

                signal = build_signal(
                    symbol=symbol,
                    entry=setup.entry_price,
                    sl=setup.sl,
                    atr_val=setup.atr_at_detection,
                    df_4h_htf=df_4h,
                    regime=regime,
                    breadth=breadth,
                    htf_bias=htf,
                    asset_quality=aq,
                    rvol_val=None,
                    sweep=sweep_full,
                    displacement=displacement_full,
                    fvg=fvg_full,
                    confirmation=result["confirmation"],
                )

                state.remove_pending_setup(symbol)

                if signal.get("rejected"):
                    log.info(f"{symbol}: تم رفض الإشارة عند التفعيل -> {signal.get('reason')}")
                    continue

                log.info(f"{symbol}: ✅ إشارة شراء — Score={signal['score']} ({signal['rating']})")
                notifier.send_signal(signal)
                state.mark_signal_sent(symbol, Config.SIGNAL_COOLDOWN_MINUTES)

        except Exception as e:
            log.exception(f"{symbol}: خطأ أثناء تحديث الـpending setup: {e}")


def scan_for_new_setups(exchange, state, universe, high_quality_only: bool, df_15m_cache) -> None:
    for symbol in universe:
        if state.is_in_cooldown(symbol):
            continue
        if state.get_pending_setup(symbol):
            continue  # قيد التتبع بالفعل

        try:
            df_15m = exchange.fetch_ohlcv_df(symbol, "15m", limit=Config.SWEEP_SWING_LOOKBACK + 60)
            df_15m_cache[symbol] = df_15m

            detection = scan_symbol_for_new_setup(df_15m)
            if not detection:
                continue

            setup = create_pending_setup(
                symbol, detection["sweep"], detection["fvg"], detection["atr_val"], now_ts=time.time()
            )
            state.add_pending_setup(setup)
            log.info(
                f"{symbol}: setup جديد -> entry={setup.entry_price:.6f} sl={setup.sl:.6f} "
                f"(sweep penetration={detection['sweep']['penetration_atr']:.2f} ATR, "
                f"displacement={detection['displacement']['body_atr_ratio']:.2f} ATR)"
            )
        except Exception as e:
            log.warning(f"{symbol}: خطأ أثناء المسح ({e})")
            continue


def scan_cycle(exchange, state, notifier) -> None:
    df_15m_cache: dict = {}

    # 0) BTC Regime
    btc_1h = exchange.fetch_ohlcv_df(Config.BTC_SYMBOL, "1h", limit=Config.BTC_1H_CANDLES)
    regime = compute_btc_regime(btc_1h)
    if regime["shock"]:
        log.info(f"SHOCK regime ({regime['shock_reasons']}) -> NO NEW LONGS هذه الدورة.")
        # لا نزال نُحدّث الـpending setups لفحص الإلغاء/الانتهاء حتى في حالة الصدمة
        update_pending_setups(exchange, state, notifier, regime, {"breadth_pct": 0.0, "status": "UNKNOWN"}, df_15m_cache)
        return
    if not regime["trend_ok"] or not regime["vol_regime_ok"]:
        log.info("BTC regime غير مقبول -> تخطي البحث عن setups جديدة هذه الدورة.")

    # 1) Universe + Market Breadth
    universe = exchange.get_usdt_spot_universe()
    log.info(f"عدد الأصول ضمن العالم (universe): {len(universe)}")

    breadth_data_4h = {}
    for sym in universe:
        try:
            breadth_data_4h[sym] = exchange.fetch_ohlcv_df(sym, "4h", limit=Config.BREADTH_EMA_PERIOD + 10)
        except Exception as e:
            log.debug(f"{sym}: فشل جلب 4H لحساب الـbreadth ({e})")
    breadth = compute_market_breadth(breadth_data_4h)
    log.info(f"Market Breadth: {breadth['breadth_pct']:.1f}% ({breadth['status']})")

    # 2) تحديث الـpending setups أولًا (بغض النظر عن السماح بصفقات جديدة)
    update_pending_setups(exchange, state, notifier, regime, breadth, df_15m_cache)

    # 3) البحث عن setups جديدة فقط إذا كانت بيئة السوق تسمح
    if regime["shock"] or not regime["trend_ok"] or not regime["vol_regime_ok"]:
        return
    if breadth["breadth_pct"] < Config.BREADTH_WEAK_MIN:
        log.info("Market breadth ضعيف جدًا -> لا صفقات جديدة هذه الدورة.")
        return

    high_quality_only = breadth["breadth_pct"] < Config.BREADTH_STRONG_MIN
    scan_for_new_setups(exchange, state, universe, high_quality_only, df_15m_cache)


def main():
    exchange = ExchangeClient()
    notifier = TelegramNotifier(Config.TELEGRAM_BOT_TOKEN, Config.TELEGRAM_CHAT_ID)
    state = StateStore(Config.STATE_FILE)

    log.info("=" * 60)
    log.info("ICT Buy Algorithm Bot — بدء التشغيل")
    log.info("⚠️  هذه الاستراتيجية 'research specification' غير مُثبتة الربحية بعد.")
    log.info("    يجب إجراء Backtest / Walk-Forward قبل استخدامها بأموال حقيقية.")
    log.info("=" * 60)

    while True:
        try:
            scan_cycle(exchange, state, notifier)
        except Exception as e:
            log.exception(f"خطأ غير متوقع في دورة الفحص: {e}")
        time.sleep(Config.SCAN_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
