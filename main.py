"""
main.py
=======
حلقة التشغيل الحية (Live Loop)، مُحدَّثة لحل مشكلتين واقعيتين على Render:

  1) الحظر (HTTP 418) من Binance بسبب حجم الطلبات: 
     - Market Breadth (4H) لم يعد يُطلب كل دورة (60 ثانية) لكل الـ~44 عملة،
       بل يُخزَّن مؤقتًا (cache) لمدة BREADTH_CACHE_SECONDS (15 دقيقة افتراضيًا)
       -- هذا لا يؤثر على دقة الاستراتيجية لأن شمعة 4H أصلًا لا تُغلق إلا كل
       4 ساعات، فإعادة حسابها كل 60 ثانية كانت زيادة غير مبررة أصلًا.
     - نفس بيانات الـ4H المخزَّنة تُعاد استخدامها عند بناء الإشارة النهائية
       (بدل طلب منفصل لكل إشارة) عبر get_cached_4h().
     - عند رصد حظر فعلي (ExchangeBackoffError من exchange_client.py)، تتوقف
       الحلقة الرئيسية فورًا عن أي طلب جديد وتنام لفترة أطول، بدل الاستمرار
       بالمحاولة كل 60 ثانية وتمديد مدة الحظر.

  2) لوحة تحكم حيّة عبر Telegram: كل تغيّر في حالة أي setup (جديد / مُفعّل /
     مرفوض بعد الارتداد / مُلغى / منتهي الصلاحية) يُرسَل كرسالة فورية، بالإضافة
     إلى ملخص دوري بعد كل دورة مسح. ملف bot_state.json المحلي يبقى كنسخة
     احتياطية كما هو دون أي تغيير.

  3) خادم HTTP للـ Health Check (لكي يعمل البوت كـ Web Service على Render).

  4) مناطق الدخول المتعددة (FVG → Order Block → Breaker Block → OTE) ومنطق
     التأكيد الجديد (Rejection Wick و Micro MSS و CVD/Delta) بدلاً من RSI/EMA.
"""

from __future__ import annotations
import logging
import time
import os
import threading
import pandas as pd
from http.server import HTTPServer, BaseHTTPRequestHandler
from collections import deque
from dataclasses import dataclass, field
from signal_log import log_signal_event, ensure_schema, log_setup_event, log_regime_snapshot, get_breadth_min_since, log_buy_event
from trade_tracker import add_trade as _tracker_add_trade, check_active_trades, ensure_trades_schema, fetch_buy_trades, open_trades, fetch_strategy_stats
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

    def do_HEAD(self):
        # دعم طلبات HEAD التي قد ترسلها بعض خدمات المراقبة
        if self.path == "/" or self.path == "/health":
            self.send_response(200)
            self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

def run_health_server():
    """تشغيل خادم HTTP في خلفية البوت لاستقبال طلبات الصحة."""
    server = HTTPServer(("0.0.0.0", PORT), HealthHandler)
    log = logging.getLogger("ICT-Buy-Bot.health")
    log.info(f"✅ Health check server running on port {PORT}")
    server.serve_forever()

# تشغيل الخادم في خيط منفصل (daemon=True يعني ينتهي تلقائياً إذا انتهى البرنامج الرئيسي)
health_thread = threading.Thread(target=run_health_server, daemon=True)
health_thread.start()

# ----------------------------------------------------------------
# منع الإيقاف التلقائي على الخطة المجانية في Render (يُوقف الخدمة بعد 15 دقيقة بلا طلبات واردة).
# خيط يرسل طلب GET إلى الرابط العام للخدمة نفسها كل 5 دقائق ليمرّ عبر بوابة Render فيُحسب طلبًا واردًا.
# الرابط يُؤخذ تلقائيًا من RENDER_EXTERNAL_URL (تضبطه Render بنفسها)، أو من KEEPALIVE_URL يدويًا.
# ملاحظة: لا يستطيع هذا الخيط إيقاظ الخدمة إن نامت أو ماتت العملية؛ للحماية الكاملة استخدم أيضًا
# خدمة خارجية (UptimeRobot / cron-job.org) تضرب نفس الرابط.
# ----------------------------------------------------------------
KEEPALIVE_INTERVAL_SECONDS = int(os.environ.get("KEEPALIVE_INTERVAL_SECONDS", 300))


def run_keepalive():
    import urllib.request
    klog = logging.getLogger("ICT-Buy-Bot.keepalive")
    base = (os.environ.get("KEEPALIVE_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/")
    if not base:
        klog.warning("⚠️ لا RENDER_EXTERNAL_URL ولا KEEPALIVE_URL -- لن يعمل keep-alive الداخلي.")
        return
    url = base + "/health"
    klog.info(f"✅ Keep-alive يعمل: GET {url} كل {KEEPALIVE_INTERVAL_SECONDS}s")
    time.sleep(60)  # انتظار اكتمال الإقلاع قبل أول طلب
    while True:
        try:
            with urllib.request.urlopen(url, timeout=20) as resp:
                klog.debug(f"keep-alive: HTTP {resp.status}")
        except Exception as e:
            klog.warning(f"keep-alive فشل: {e}")
        time.sleep(KEEPALIVE_INTERVAL_SECONDS)


keepalive_thread = threading.Thread(target=run_keepalive, daemon=True)
keepalive_thread.start()

# ================================================================
# 2. استيراد مكونات البوت الأساسية
# ================================================================
from config import Config, BuyConfig
from exchange_client import ExchangeClient, ExchangeBackoffError
from telegram_notifier import TelegramNotifier
from state_store import StateStore
from indicators import ema, rsi, atr, adaptive_rvol
from market_regime import compute_btc_regime
from market_breadth import compute_market_breadth
from asset_quality import check_asset_quality
from htf_bias import check_htf_bias
from signal_engine import scan_symbol_for_new_setup, build_signal
from entry_engine import create_pending_setup, evaluate_pending_setup, evaluate_with_catchup, signal_limit_entry
from key_levels import KeyLevelsCache, run_level_alerts
from reversal import detect_reversal_candle, build_reversal_signal, new_watch, update_watch

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("ICT-Buy-Bot")


def add_trade(t: dict) -> bool:
    """يحفظ الصفقة للمتابعة (trade_tracker) ثم يرسلها للتنفيذ التلقائي على Binance إن كان AUTO_TRADE=1.
    كل مسارات الإشارات تمر من هنا بعد وصول الرسالة فعلياً. أي فشل في التنفيذ لا يؤثر على البوت."""
    saved = _tracker_add_trade(t)
    if os.getenv("AUTO_TRADE") == "1":
        try:
            import auto_trade
            auto_trade.submit(t)
        except Exception as e:
            log.warning(f"{t.get('symbol')}: تعذّر تمرير الإشارة للتنفيذ التلقائي ({e})")
    return saved


def _auto_trade_setup(notifier) -> None:
    if os.getenv("AUTO_TRADE") != "1":
        return
    try:
        import auto_trade, binance_exec
        auto_trade.set_notifier(notifier)
        auto_trade.start_housekeeping()
        log.info(f"🤖 التنفيذ التلقائي مفعّل على Binance [{binance_exec.ENV}]")
        notifier.send_text(notifier.state_chat_id, f"🤖 التنفيذ التلقائي مفعّل [{binance_exec.ENV}]")
    except Exception as e:
        log.exception(f"تعذّر تفعيل التنفيذ التلقائي ({e}) -- يستمر البوت بدونه.")

# ----------------------------------------------------------------------
# ثوابت تُقرأ من config.py إن وُجدت، وإلا تُستخدم هذه الافتراضيات مباشرة
# (لا حاجة لتعديل config.py لتشغيل الإصلاحات أدناه).
# ----------------------------------------------------------------------
BREADTH_CACHE_SECONDS = getattr(Config, "BREADTH_CACHE_SECONDS", 900)       # 15 دقيقة
REGIME_LOG_INTERVAL_SECONDS = getattr(Config, "REGIME_LOG_INTERVAL_SECONDS", 300)
CYCLE_SUMMARY_INTERVAL_CYCLES = getattr(Config, "CYCLE_SUMMARY_INTERVAL_CYCLES", 1)

# ترجمة أسباب الإلغاء/الانتهاء/الرفض إلى نص عربي مفهوم لرسائل Telegram
CANCEL_REASONS_AR = {
    "close_below_entry_zone": "إغلاق شمعة كامل تحت منطقة الدخول (FVG/OB/Breaker/OTE)",
    "sweep_low_invalidated": "انكسار قاع الـSweep",
    "ote_leg_extended": "امتدت الموجة لقمة أعلى قبل عودة السعر للمنطقة، فلم يعد نطاق OTE صالحًا",
    "sl_breached_by_wick": "كسر ذيل الشمعة وقف الخسارة خارج نافذة الاستعادة",
    "sl_breach_too_deep": "اختراق وقف الخسارة أعمق من الحد المسموح (انهيار حقيقي)",
    "sl_breach_risk_too_wide": "الوقف الجديد بعد الاختراق يجعل المخاطرة أوسع من المسموح",
    "ote_leg_extended": "امتدت الموجة لقمة أعلى قبل لمس منطقة OTE",
}
EXPIRE_REASONS_AR = {
    "no_retracement_before_expiry": "لم يصل السعر إلى منطقة الدخول خلال المدة المسموحة",
    "price_confirmation_not_reached_before_expiry": "وصل السعر لمنطقة الدخول لكن لم يتأكد ((لم يُرصد تأكيد صالح اجتاز بوابة الشمعة)) قبل انتهاء الصلاحية",
    "zone_broken_no_reclaim_in_window": "اخترق السعر المنطقة ولم يستعدها خلال نافذة الارتداد",
}
REJECTION_REASONS_AR = {
    "invalid_risk_non_positive": "خطأ في حساب المخاطرة (SL غير منطقي)",
    "no_opposing_liquidity_target": "لا يوجد هدف ربح واضح (لا سيولة معاكسة قريبة)",
    "hard_gate_failed": "فشل أحد الشروط الإلزامية",
    "non_positive_expected_value": "القيمة المتوقعة (EV) سلبية",
    "score_below_invalid_threshold": "التقييم النهائي أقل من الحد الأدنى",
    "price_extended_chasing": "السعر ابتعد كثيرًا عن منطقة الدخول (مطاردة سعر)",
    "breadth_medium_requires_min_score": "اتساع السوق متوسط (40-55%) والتقييم أقل من الحد المطلوب",
    "breadth_weak_requires_min_score": "اتساع السوق ضعيف (أقل من 40%) والتقييم أقل من الحد المطلوب",
}
def format_watch_list(state) -> str:
    """نص أمر /watch: العملات التي ينتظر البوت دخولها."""
    items = sorted(list(state.data["pending_setups"].items()))   # نسخة: الأمر يأتي من خيط آخر
    reversals = sorted(list(state.data.get("reversal_watch", {}).items()))
    if not items and not reversals:
        return "👀 لا توجد عملات قيد المراقبة حالياً."
    lines = [f"👀 قيد المراقبة: {len(items) + len(reversals)}"]
    for symbol, d in items:
        kind = "مراقبة ثانوية" if d.get("status") == "SECONDARY_WATCH" else "بانتظار الدخول"
        lines.append(f"\n• {symbol} ({d.get('zone_type', 'FVG')}) - {kind}\n"
                     f"  المنطقة: {d['fvg_low']:.6g} - {d['fvg_high']:.6g} | الوقف: {d['sl']:.6g}")
    for symbol, w in reversals:
        lines.append(f"\n• {symbol} - انعكاس بانتظار التأكيد\n"
                     f"  إغلاق فوق: {w['level']:.6g} | أدنى قاع: {w['low']:.6g}")
    return "\n".join(lines)


def format_strategy_stats() -> str:
    """نص أمر /state: عدد الصفقات المحسومة ونسبة الإصابة لكل استراتيجية."""
    rows = fetch_strategy_stats()
    if not rows:
        return "📊 لا توجد صفقات بعد."
    lines = ["📊 نسبة الإصابة (الإصابة = بلوغ TP1 قبل الوقف)"]
    total = wins = 0
    for r in rows:
        total += r["closed"]; wins += r["wins"]
        rate = f"{float(r['win_rate']):.1f}%" if r["closed"] else "-"
        lines.append(f"\n• {r['strategy']}\n  محسومة: {r['closed']} | رابحة: {r['wins']} | "
                     f"خاسرة: {r['losses']} | الإصابة: {rate}")
    if total:
        lines.append(f"\nالإجمالي: {total} صفقة | الإصابة: {100.0 * wins / total:.1f}%")
    return "\n".join(lines)


def format_open_trades() -> str:
    """نص أمر /open: الإشارات المفتوحة في متابعة البوت."""
    trades = open_trades()
    if not trades:
        return "📂 لا توجد صفقات مفتوحة في المتابعة."
    lines = [f"📂 الصفقات المفتوحة: {len(trades)}"]
    for t in trades:
        state_ar = "منفذة" if t.get("filled", True) else "بانتظار وصول السعر للدخول"
        if t.get("tp1_hit"):
            state_ar += " | تحقق TP1 ✅"
        lines.append(f"\n• {t['symbol']} - {state_ar}\n"
                     f"  دخول: {t['entry']:.6g} | وقف: {t['sl']:.6g}\n"
                     f"  TP1: {t['tp1']:.6g} | TP2: {t['tp2']:.6g}")
    return "\n".join(lines)


SECONDARY_WATCH_REASONS_AR = {
    "no_retracement_before_expiry": "لم يصل السعر لمنطقة الدخول خلال النافذة الأساسية -- تم تمديد المراقبة",
    "price_confirmation_not_reached_before_expiry": "وصل السعر لمنطقة الدخول لكن لم يتأكد خلال النافذة الأساسية -- تم تمديد المراقبة",
}


def _format_score_gate_details(signal: dict) -> str:
    """تفاصيل رفض بوابة النتيجة (breadth): النتيجة والحد المطلوب والاتساع، ونتيجة ما قبل الاستبعاد إن وُجدت."""
    score = signal.get("score") or {}
    total = score.get("total")
    required = signal.get("score_required")
    if total is None or required is None:
        return ""
    text = f"score {total:.1f} < {required:g} | breadth {signal.get('breadth_pct', 0.0):.1f}%"
    if score.get("rescaled_without") == "htf_trend":
        text += f" | بدون نقاط HTF (الأصلية {score.get('raw_total'):.1f})"
    return text


def _format_hard_gate_failures(signal: dict) -> str:
    hard = signal.get("hard_gates") or {}
    gates = hard.get("gates") or {}
    failed = [k for k, v in gates.items() if not v]
    return "، ".join(failed) if failed else ""


@dataclass
class RuntimeCache:
    """كاش داخل الذاكرة يعيش طوال عمر تشغيل العملية، لتقليل الطلبات المكررة."""
    breadth: dict | None = None
    breadth_computed_at: float = 0.0
    df_4h_cache: dict = field(default_factory=dict)  # symbol -> (df, fetched_at)
    cycle_count: int = 0
    last_regime_log_ts: float = 0.0
    breadth_history: deque = field(default_factory=deque)  # (ts, breadth_pct) لقياس تدهور الـbreadth ضمن compute_btc_regime
    level_cache: KeyLevelsCache = field(default_factory=KeyLevelsCache)
    buy_engine: object = None   # محرك Spot Buy المستقل (None = معطّل أو فشل بناؤه؛ SMC يعمل بدونه)
    btc_1h: object = None       # آخر شموع BTC 1H جلبتها دورة SMC (يعيد المحرك الجديد استخدامها بلا طلب إضافي)

def get_cached_4h(exchange, symbol: str, cache: RuntimeCache):
    """يُعيد بيانات 4H من الكاش إن كانت حديثة بما يكفي، وإلا يجلبها ويحدّث الكاش."""
    now = time.time()
    entry = cache.df_4h_cache.get(symbol)
    if entry is not None and (now - entry[1]) < BREADTH_CACHE_SECONDS:
        return entry[0]
    df = exchange.fetch_ohlcv_df(symbol, "4h", limit=Config.HTF_4H_CANDLES)
    cache.df_4h_cache[symbol] = (df, now)
    return df


def recent_breadth_peak(cache: RuntimeCache, now: float) -> float | None:
    """أعلى breadth_pct خلال آخر SHOCK_BREADTH_LOOKBACK_MINUTES دقيقة (None إن لا يوجد تاريخ بعد)."""
    history = cache.breadth_history
    while history and now - history[0][0] > Config.SHOCK_BREADTH_LOOKBACK_MINUTES * 60:
        history.popleft()
    return max((pct for _, pct in history), default=None)


def get_or_refresh_breadth(exchange, universe: list[str], cache: RuntimeCache) -> dict:
    """
    يعيد Market Breadth من الكاش إن كان لا يزال ضمن BREADTH_CACHE_SECONDS،
    وإلا يعيد حسابه فعليًا (وهذا هو المكان الوحيد الذي يُطلق ~44 طلب 4H دفعة
    واحدة -- ويحدث كل 15 دقيقة تقريبًا بدل كل 60 ثانية).
    """
    now = time.time()
    if cache.breadth is not None and (now - cache.breadth_computed_at) < BREADTH_CACHE_SECONDS:
        return cache.breadth

    breadth_data_4h = {}
    for sym in universe:
        try:
            breadth_data_4h[sym] = get_cached_4h(exchange, sym, cache)
        except ExchangeBackoffError:
            raise
        except Exception as e:
            log.debug(f"{sym}: فشل جلب 4H لحساب الـbreadth ({e})")

    breadth = compute_market_breadth(breadth_data_4h)
    cache.breadth = breadth
    cache.breadth_computed_at = now
    log.info(
        f"🔄 تم تحديث Market Breadth فعليًا (طلبات جديدة) -- سيُستخدم من الكاش "
        f"لمدة {BREADTH_CACHE_SECONDS // 60} دقيقة تقريبًا."
    )
    return breadth

_reported_errors: set = set()

def _blocked_summary_ar(setup) -> str:
    """آخر تأكيدات رُصدت لكن حجبتها بوابة الشمعة (لرسائل الانتهاء/التمديد)."""
    snap = setup.detection_snapshot if isinstance(setup.detection_snapshot, dict) else {}
    rec = snap.get("_blocked") or []
    if not rec:
        return ""
    lines = [f"• {r['ts'][11:16]} {r.get('method')}: {'+'.join(r.get('reasons') or [])}" for r in rec[-3:]]
    return "\nتأكيدات رُصدت لكن حجبتها بوابة الشمعة:\n" + "\n".join(lines)
  
def update_pending_setups(exchange, state, notifier, regime, breadth, df_15m_cache, cache: RuntimeCache) -> None:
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

            about_to_touch = float(df_15m["low"].iloc[-1]) <= setup.entry_price
            delta_info = None
            if setup.retracement_touched or about_to_touch:
                delta_info = exchange.fetch_last_candle_delta(symbol, "15m")

            result = evaluate_with_catchup(
                setup, df_15m, rsi14=rsi14, ema_fast_series=ema_fast,
                ema_slow_series=ema_slow, delta_info=delta_info,
            )

            if result["action"] == "WAIT":
                state.update_pending_setup(setup)
                if setup.retracement_touched:
                    _c = result.get("confirmation") or {}
                    log.info(
                        f"{symbol}: لمس المنطقة لكن لا تأكيد بعد | "
                        f"wick={(_c.get('rejection_wick') or {}).get('lower_wick_ratio')} "
                        f"close_pos={(_c.get('rejection_wick') or {}).get('close_position')} "
                        f"micro_high={(_c.get('micro_mss') or {}).get('micro_high')} "
                        f"close={float(df_15m['close'].iloc[-1])} zone_high={setup.zone_high}"
                        f"close={float(df_15m['close'].iloc[-1])} zone_high={setup.zone_high} "
                        f"gate={(_c.get('candle_gate') or {}).get('reasons')}"
                    )
                continue
              
            if result["action"] == "SECONDARY_WATCH_ENTER":
                reason_ar = SECONDARY_WATCH_REASONS_AR.get(result["reason"], result["reason"])
                log.info(f"{symbol}: setup دخل مراقبة ثانوية ({reason_ar})")
                state.update_pending_setup(setup)
                log_setup_event(symbol, "SECONDARY_WATCH_ENTER", setup, reason=result["reason"])
                notifier.send_secondary_watch(symbol, reason_ar + _blocked_summary_ar(setup)) 
                continue

            if result["action"] in ("CANCEL", "EXPIRE"):
                log.info(f"{symbol}: setup {result['action']} ({result['reason']})")
                log_setup_event(symbol, result["action"], setup, reason=result["reason"])
                state.remove_pending_setup(symbol)
                if result["action"] == "CANCEL":
                    reason_ar = CANCEL_REASONS_AR.get(result["reason"], result["reason"])
                    notifier.send_cancel(symbol, reason_ar)
                else:
                    reason_ar = EXPIRE_REASONS_AR.get(result["reason"], result["reason"])
                    notifier.send_expire(symbol, reason_ar + _blocked_summary_ar(setup))
                    state.mark_setup_expired(
                        symbol, setup.swing_low, setup.sweep_low,
                        Config.EXPIRED_SETUP_REDETECT_COOLDOWN_MINUTES,
                    )
                continue

            if result["action"] == "TRIGGER":
                _c = result.get("confirmation") or {}
                log.info(
                    f"{symbol}: TRIGGER method={_c.get('method')} "
                    f"close={float(df_15m['close'].iloc[-1])} zone=[{setup.zone_low}, {setup.zone_high}] "
                    f"waited={setup.candles_waited}"
                )
                atr14 = atr(df_15m, 14)
                df_4h = get_cached_4h(exchange, symbol, cache)
                htf = check_htf_bias(df_4h)

                order_book = exchange.fetch_order_book(symbol)
                ticker = exchange.fetch_ticker(symbol)
                aq = check_asset_quality(
                    symbol,
                    quote_volume_24h=ticker.get("quoteVolume") or 0,
                    order_book=order_book,
                    daily_quote_volume_history=None,
                    listing_age_days=exchange.get_listing_age_days(symbol),
                    tick_size=exchange.get_price_tick(symbol),
                )

                # جديد: حساب RVOL الفعلي بدل rvol_val=None الثابت. يتطلب نافذة
                # 15m أطول بكثير من df_15m المستخدم لبقية الفحوصات (80 شمعة لا
                # تكفي لـadaptive_rvol التي تحتاج تاريخًا بعدد أيام RVOL_LOOKBACK_DAYS)
                # -- لذلك طلب مخصص هنا فقط عند TRIGGER (حدث نادر)، وليس كل دورة.
                # الحد الأقصى 960 (~10 أيام) بدل RVOL_LOOKBACK_DAYS الكامل (20 يومًا
                # = 1920 شمعة) لأن حد Binance الأقصى للطلب الواحد هو 1000 شمعة؛
                # adaptive_rvol تتعامل بأمان مع تاريخ أقل (تحتاج 3 نقاط مقارنة
                # كحد أدنى فقط، وليس 20 بالضرورة).
                bars_per_day = (24 * 60) // Config.BAR_MINUTES_15M
                rvol_limit = min(Config.RVOL_LOOKBACK_DAYS * bars_per_day + 20, 960)
                rvol_val = None
                try:
                    df_15m_rvol = exchange.fetch_ohlcv_df(symbol, "15m", limit=rvol_limit)
                    rvol_series = adaptive_rvol(
                        df_15m_rvol, lookback_days=Config.RVOL_LOOKBACK_DAYS, bar_minutes=Config.BAR_MINUTES_15M
                    )
                    _snap0 = getattr(setup, "detection_snapshot", None) or {}
                    _disp_ts = (_snap0.get("displacement") or {}).get("displacement_ts")
                    last_rvol = None
                    if len(rvol_series):
                        last_rvol = rvol_series.iloc[-1]   # احتياطي
                        if _disp_ts:
                            _ts = rvol_series.index.get_indexer([pd.Timestamp(_disp_ts)])[0]
                            if _ts != -1:
                                last_rvol = rvol_series.iloc[_ts]
                    if last_rvol is not None and last_rvol == last_rvol:  # فحص NaN بنفس أسلوب بقية الملفات
                        rvol_val = float(last_rvol)
                except Exception as e:
                    log.debug(f"{symbol}: فشل حساب RVOL ({e}) -- سيُستخدم None بأمان (نفس السلوك القديم كـfallback فقط)")

                # تصحيح جوهري: نستخدم اللقطة المحفوظة وقت إنشاء الـSetup بدل
                # إعادة مسح السوق -- إعادة المسح قد تكتشف حدثًا مختلفًا كليًا
                # عن الذي أنشأ هذا الـSetup فعليًا (خلل هوية إشارة حقيقي)، وكانت
                # تُسبب أيضًا انهيارًا صامتًا (TypeError) عند فشلها كليًا.
                # getattr بدل الوصول المباشر: يبقى آمنًا حتى لو لم يُحدَّث
                # state_store.py بعد لإضافة حقل detection_snapshot.
                snapshot = getattr(setup, "detection_snapshot", None) or {}
                sweep_full = snapshot.get("sweep") or {
                    "swing_low": setup.swing_low, "sweep_low": setup.sweep_low, "penetration_atr": 0.0,
                }
                displacement_full = snapshot.get("displacement") or {"body_atr_ratio": 0.0}
                zone_full = snapshot.get("zone") or {
                    "type": setup.zone_type, "zone_low": setup.zone_low, "zone_high": setup.zone_high, "fresh": True,
                }
              
                try:
                    _levels = cache.level_cache.ensure(exchange, symbol) if Config.KEY_LEVELS_ENABLED else None
                except ExchangeBackoffError:
                    raise
                except Exception as e:
                    log.debug(f"{symbol}: تعذر جلب المستويات ({e})")
                    _levels = None
                  
                _rec = (result.get("confirmation") or {}).get("sl_recovery") or {}
                trade_sl = float(_rec.get("new_sl", setup.sl)) 
                market_price = float(df_15m["close"].iloc[-1])
                live_entry = min(market_price, signal_limit_entry(setup))   # الإشارة تحمل سعر دخول Limit داخل المنطقة؛ لا مطاردة
                df_1h = exchange.fetch_ohlcv_df(symbol, "1h", limit=200)
                signal = build_signal(
                    symbol=symbol,
                    entry=live_entry,
                    sl=trade_sl,
                    atr_val=setup.atr_at_detection,
                    df_4h_htf=df_4h,
                    regime=regime,
                    breadth=breadth,
                    htf_bias=htf,
                    asset_quality=aq,
                    rvol_val=rvol_val,
                    sweep=sweep_full,
                    displacement=displacement_full,
                    zone=zone_full,
                    confirmation=result.get("confirmation"),
                    key_levels=_levels,
                    df_1h=df_1h,
                )
                signal["setup_entry_price"] = setup.entry_price
                signal["market_price"] = market_price
                signal["entry_is_limit"] = bool(market_price > live_entry * 1.0005)
                log_signal_event(symbol, signal) 

                state.remove_pending_setup(symbol)

                if signal.get("rejected"):
                    log.info(f"{symbol}: تم رفض الإشارة عند التفعيل -> {signal.get('reason')}")
                    reason_ar = REJECTION_REASONS_AR.get(signal.get("reason"), signal.get("reason", "غير معروف"))
                    details = _format_hard_gate_failures(signal) if signal.get("reason") == "hard_gate_failed" else ""
                    if signal.get("reason") in ("breadth_medium_requires_min_score", "breadth_weak_requires_min_score"):
                        details = _format_score_gate_details(signal)
                    if signal.get("reason") == "price_extended_chasing":
                        details = f"entry={signal.get('entry'):.6f} | zone_high={signal.get('zone_high'):.6f}"
                    notifier.send_rejected(symbol, reason_ar, details)
                    state.mark_setup_expired(
                        symbol, setup.swing_low, setup.sweep_low,
                        Config.EXPIRED_SETUP_REDETECT_COOLDOWN_MINUTES,
                    )
                    continue

                log.info(f"{symbol}: ✅ إشارة شراء — Score={signal['score']} ({signal['rating']})")
                msg_id = notifier.send_signal(signal)
                state.mark_signal_sent(symbol, Config.SIGNAL_COOLDOWN_MINUTES)
                if msg_id is not None:   # لا نتتبع صفقة لم تصل فعليًا إلى القروب
                    saved = add_trade({
                        "symbol": symbol,
                        "entry": signal["entry"], "sl": signal["sl"],
                        "tp1": signal["tp1"], "tp2": signal["tp2"], "tp3": signal.get("tp3"),
                        "message_id": msg_id,
                        "start_candle_ts": str(df_15m.index[-1]),   # تُفحص الشموع الأحدث منها فقط
                        "entry_is_limit": signal.get("entry_is_limit"),
                    })
                    if not saved:
                        notifier.send_text(
                            notifier.state_chat_id,
                            f"⚠️ {symbol}: لم تُحفظ الصفقة في Neon -- لن تصل تنبيهات TP/SL لهذه الإشارة.",
                        )

        except ExchangeBackoffError:
            raise
        except Exception as e:
            log.exception(f"{symbol}: خطأ أثناء تحديث الـpending setup: {e}")
            try:
                _key = f"{symbol}:{type(e).__name__}:{str(e)[:60]}"
                if _key not in _reported_errors:
                    _reported_errors.add(_key)
                    notifier.send_text(notifier.state_chat_id,
                        f"⚠️ خطأ برمجي أثناء معالجة {symbol}\n{type(e).__name__}: {e}")
            except Exception:
                pass


def _candle_snapshot(df_15m, idx) -> dict | None:
    """لقطة OHLC + الطابع الزمني لشمعة واحدة -- لأغراض signal_log فقط."""
    if idx is None or not isinstance(idx, (int, float)) or idx < 0 or idx >= len(df_15m):
        return None
    idx_int = int(idx)
    row = df_15m.iloc[idx_int]
    return {
        "idx": idx_int,
        "timestamp": str(df_15m.index[idx_int]),
        "open": float(row["open"]), "high": float(row["high"]),
        "low": float(row["low"]), "close": float(row["close"]),
    }


def scan_for_new_setups(exchange, state, notifier, universe, df_15m_cache, cache=None) -> None:
    for symbol in universe:
        if state.is_in_cooldown(symbol):
            continue
        if state.get_pending_setup(symbol):
            continue

        try:
            df_15m = exchange.fetch_ohlcv_df(symbol, "15m", limit=Config.SWEEP_SWING_LOOKBACK + 60)
            df_15m_cache[symbol] = df_15m

            detection = scan_symbol_for_new_setup(
                df_15m,
                skip_fn=lambda sw, _s=symbol: state.is_same_setup_recently_expired(
                    _s, sw.get("swing_low"), sw.get("sweep_low")
                ),
                key_levels=(cache.level_cache.get(symbol) if cache is not None else None),
            )
            if not detection or not isinstance(detection, dict):
                continue

            sw = detection.get("sweep")
            if not sw or not isinstance(sw, dict):
                continue

            if state.is_same_setup_recently_expired(symbol, sw.get("swing_low"), sw.get("sweep_low")):
                continue

            disp = detection.get("displacement")
            if not disp or not isinstance(disp, dict):
                continue

            zone_dict = detection.get("zone")
            if not zone_dict or not isinstance(zone_dict, dict):
                continue

            setup = create_pending_setup(
                symbol, sw, disp, zone_dict, detection.get("atr_val", 0.0), now_ts=time.time(),
                df_1h=exchange.fetch_ohlcv_df(symbol, "1h", limit=200),
            )
            state.add_pending_setup(setup)

            penetration_atr_val = sw.get("penetration_atr") or 0.0
            body_atr_ratio_val = disp.get("body_atr_ratio") or 0.0
            log.info(
                f"{symbol}: setup جديد ({setup.zone_type}) -> entry={setup.entry_price:.6f} sl={setup.sl:.6f} "
                f"(sweep penetration={penetration_atr_val:.2f} ATR, "
                f"displacement={body_atr_ratio_val:.2f} ATR)"
            )

            zone_detail = zone_dict.get("detail", {}) if isinstance(zone_dict.get("detail"), dict) else {}
            zone_type_detected = zone_dict.get("type")
            origin_idx = zone_detail.get("ob_idx", zone_detail.get("breaker_idx", zone_detail.get("formed_idx")))

            isolation_window = None
            if zone_type_detected == "OB":
                isolation_window = Config.OB_ISOLATION_WINDOW
            elif zone_type_detected == "BREAKER":
                isolation_window = Config.BREAKER_ISOLATION_WINDOW

            isolation_check_lows = None
            if origin_idx is not None and isinstance(origin_idx, (int, float)) and isolation_window is not None:
                orig_int = int(origin_idx)
                isolation_check_lows = [
                    float(x) for x in df_15m["low"].iloc[max(0, orig_int - isolation_window):orig_int]
                ]

            disp_idx = disp.get("displacement_idx")
            extra = {
                "swing_idx": sw.get("swing_idx"),
                "sweep_idx": sw.get("sweep_idx"),
                "displacement_idx": disp_idx,
                "penetration_atr": sw.get("penetration_atr"),
                "displacement_body_atr": disp.get("body_atr_ratio"),
                "swing_candle": _candle_snapshot(df_15m, sw.get("swing_idx")),
                "sweep_candle": _candle_snapshot(df_15m, sw.get("sweep_idx")),
                "displacement_candle": _candle_snapshot(df_15m, disp_idx),
                "zone_origin_candle": _candle_snapshot(df_15m, origin_idx),
                "isolation_check_lows": isolation_check_lows,
                "sweep_key_level": sw.get("key_level"),
            }
            log_setup_event(symbol, "NEW", setup, extra=extra)

            notifier.send_new_setup(symbol, setup, sw, disp)
        except ExchangeBackoffError:
            raise
        except Exception as e:
            log.warning(f"{symbol}: خطأ أثناء المسح ({e})")
            continue

def scan_for_reversals(exchange, state, notifier, universe, df_15m_cache, regime, breadth, cache) -> None:
    """مسار الانعكاس بعد هبوط حاد (reversal.py). يعيد استخدام شموع 15M المجلوبة في المسح بلا طلبات إضافية."""
    if not getattr(Config, "REVERSAL_ENABLED", False):
        return
    watches = state.data.setdefault("reversal_watch", {})

    # 1) شمعة رفض جديدة -> مراقبة فقط (بلا شراء)
    for symbol in universe:
        if symbol in watches or state.is_in_cooldown(symbol):
            continue
        df_15m = df_15m_cache.get(symbol)
        try:
            if df_15m is None:   # يحدث عندما لا يعمل مسح SMC هذه الدورة
                df_15m = exchange.fetch_ohlcv_df(symbol, "15m", limit=Config.SWEEP_SWING_LOOKBACK + 60)
                df_15m_cache[symbol] = df_15m
            det = detect_reversal_candle(df_15m)
            if not det or state.was_reversal_seen(symbol, det["candle_ts"]):
                continue
            watches[symbol] = new_watch(det)
            state.mark_reversal_seen(symbol, det["candle_ts"])
            log.info(f"{symbol}: 👁 شمعة رفض -> مراقبة حتى الإغلاق فوق {det['high']:.6g}")
        except ExchangeBackoffError:
            raise
        except Exception as e:
            log.warning(f"{symbol}: خطأ في اكتشاف الانعكاس ({e})")

    # 2) العملات المراقبة -> إشارة عند تأكيد الارتداد
    for symbol in list(watches):
        if state.is_in_cooldown(symbol):
            watches.pop(symbol)          # أُرسلت إشارة أخرى على نفس العملة
            continue
        df_15m = df_15m_cache.get(symbol)
        try:
            if df_15m is None:
                df_15m = exchange.fetch_ohlcv_df(symbol, "15m", limit=Config.SWEEP_SWING_LOOKBACK + 60)
                df_15m_cache[symbol] = df_15m
            status, det = update_watch(watches[symbol], df_15m)
            if status == "expired":
                watches.pop(symbol)
                log.info(f"{symbol}: انتهت مهلة مراقبة الانعكاس بلا تأكيد")
            if status != "confirmed":
                continue
            limit = getattr(Config, "REVERSAL_MAX_OPEN", 2)
            if limit and sum(t.get("source") == "REVERSAL" for t in open_trades()) >= limit:
                log.info(f"{symbol}: تأكيد انعكاس، لكن بلغ حد الصفقات المفتوحة -> تبقى في المراقبة")
                continue
            df_4h = get_cached_4h(exchange, symbol, cache)
            htf = check_htf_bias(df_4h)
            order_book = exchange.fetch_order_book(symbol)
            ticker = exchange.fetch_ticker(symbol)
            aq = check_asset_quality(
                symbol,
                quote_volume_24h=ticker.get("quoteVolume") or 0,
                order_book=order_book,
                daily_quote_volume_history=None,
                listing_age_days=exchange.get_listing_age_days(symbol),
                tick_size=exchange.get_price_tick(symbol),
            )
            try:
                levels = cache.level_cache.ensure(exchange, symbol) if getattr(Config, "KEY_LEVELS_ENABLED", False) else None
            except ExchangeBackoffError:
                raise
            except Exception:
                levels = None

            signal = build_reversal_signal(symbol, det, regime, breadth, aq, htf, levels)
            log_signal_event(symbol, signal)
            if signal.get("rejected"):
                watches.pop(symbol, None)
                log.info(
                    f"{symbol}: انعكاس مرفوض -> {signal.get('reason')} "
                    f"{(signal.get('hard_gates') or {}).get('failed')}"
                )
                continue

            rv = signal["reversal"]
            log.info(f"{symbol}: 🔄 إشارة انعكاس HIGH RISK -- drop={rv['drop_atr']} ATR vol={rv['volume_ratio']}x")
            msg_id = notifier.send_signal(signal)
            if msg_id is not None:   # فشل الإرسال لا يستهلك الشمعة ولا يبدأ التهدئة
                watches.pop(symbol, None)
                state.mark_signal_sent(symbol, Config.SIGNAL_COOLDOWN_MINUTES)
                if state.get_pending_setup(symbol):
                    state.remove_pending_setup(symbol)   # يمنع إشارة شراء ثانية على نفس العملة
                    notifier.send_text(notifier.signal_chat_id,
                                       f"ℹ️ {symbol}: أُلغي الـSetup المعلّق، حلّت محله إشارة الانعكاس.")
                saved = add_trade({
                    "symbol": symbol,
                    "source": "REVERSAL",
                    "setup_type": "REVERSAL_CONFIRM",
                    "entry": signal["entry"], "sl": signal["sl"],
                    "tp1": signal["tp1"], "tp2": signal["tp2"], "tp3": signal.get("tp3"),
                    "message_id": msg_id,
                    "start_candle_ts": str(df_15m.index[-1]),
                })
                if not saved:
                    notifier.send_text(
                        notifier.state_chat_id,
                        f"⚠️ {symbol}: لم تُحفظ الصفقة في Neon -- لن تصل تنبيهات TP/SL لهذه الإشارة.",
                    )
        except ExchangeBackoffError:
            raise
        except Exception as e:
            log.warning(f"{symbol}: خطأ في مسار الانعكاس ({e})")

    state.save()


def build_buy_engine(exchange, state, notifier, cache: RuntimeCache):
    """
    يبني محرك Spot Buy المستقل (buy_strategy/). أي فشل هنا لا يمنع SMC من العمل: يُرجع None.
    يعيد استخدام: get_cached_4h (كاش 4H)، exchange.fetch_ticker، add_trade/trade_tracker، StateStore (مفتاح مستقل).
    """
    if not BuyConfig.ENABLED:
        log.info("المحرك الجديد (Spot Buy) معطّل (BUY_ENGINE_ENABLED=false).")
        return None
    try:
        # المجلد buy_strategy موجود داخل buy_engine_update/ وليس في الجذر: نضيفه لمسار الاستيراد
        # (append لا insert، كي لا يحجب أي ملف في الجذر يحمل الاسم نفسه).
        import sys as _sys
        _be_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "buy_engine_update")
        if os.path.isdir(_be_dir) and _be_dir not in _sys.path:
            _sys.path.append(_be_dir)
        from buy_strategy import BuyEngine, ExchangeDataProvider, BuyStateManager, stats as buy_stats
        provider = ExchangeDataProvider(
            exchange, BuyConfig, get_4h_fn=lambda sym: get_cached_4h(exchange, sym, cache),
            btc_symbol=Config.BTC_SYMBOL,
        )
        engine = BuyEngine(
            BuyConfig, BuyStateManager(state, BuyConfig), notifier, provider,
            # Tickers الدورة الحالية مخزّنة أصلًا في exchange._last_tickers (من get_usdt_spot_universe): بلا طلب لكل رمز.
            ticker_fn=lambda sym: (getattr(exchange, "_last_tickers", None) or {}).get(sym) or exchange.fetch_ticker(sym),
            flow_fn=getattr(exchange, "fetch_last_candle_delta", None),   # Taker Buy/Sell لشمعة 15M (تأكيد اختياري؛ يعيد None عند الفشل)
            rows_fn=lambda: fetch_buy_trades(days=8),
            add_trade_fn=add_trade,
            log_event_fn=log_buy_event,
            reraise=(ExchangeBackoffError,),
            btc_symbol=Config.BTC_SYMBOL,
        )
        notifier.buy_stats_fn = lambda: buy_stats.format_report(fetch_buy_trades(days=None), BuyConfig)
        log.info("✅ تم تفعيل محرك Spot Buy المستقل بالتوازي مع SMC.")
        return engine
    except Exception as e:
        log.exception(f"تعذّر بناء محرك Spot Buy ({e}) -- يستمر SMC بدونه.")
        return None


def run_buy_engine_safely(cache: RuntimeCache, universe, regime, breadth, df_15m_cache) -> None:
    """يشغّل المحرك الجديد معزولًا: لا يوقف SMC مهما حدث فيه (والعكس صحيح)."""
    engine = cache.buy_engine
    if engine is None:
        return
    try:
        engine.provider.bind_cycle(df_15m_cache, cache.btc_1h)   # قراءة فقط من شموع 15M وBTC 1H التي جلبها SMC هذه الدورة
        engine.run_cycle(universe, regime, breadth)
    except ExchangeBackoffError as e:
        log.warning(f"[BuyEngine] حظر/تهدئة من Binance ({e}) -- تخطي المحرك الجديد هذه الدورة.")
    except Exception as e:
        log.exception(f"[BuyEngine] خطأ غير متوقع في المحرك الجديد (SMC غير متأثر): {e}")


def _log_regime_if_due(regime: dict, breadth: dict, cache: RuntimeCache) -> None:
    now = time.time()
    if now - cache.last_regime_log_ts >= REGIME_LOG_INTERVAL_SECONDS:
        log_regime_snapshot(regime, breadth)
        cache.last_regime_log_ts = now
      
def scan_cycle(exchange, state, notifier, cache: RuntimeCache) -> None:
    df_15m_cache: dict = {}
    cache.cycle_count += 1
    check_active_trades(exchange, notifier)   # قبل أي return مبكر (مثل SHOCK) كي لا تتوقف التنبيهات

    # 0) Universe + Market Breadth -- يُحسبان الآن قبل BTC Regime (بدل بعده) لأن
    #    compute_btc_regime يحتاج breadth الحالي وbreadth الدورة السابقة لتفعيل
    #    شرط "تدهور الـbreadth" ضمن حالات الصدمة (كان معطَّلاً فعليًا من قبل لأن
    #    الاستدعاء لم يكن يمرر أي منهما). get_or_refresh_breadth مكلفة فعليًا
    #    فقط عند انتهاء صلاحية الكاش (~كل 15 دقيقة)، وليس كل دورة 60 ثانية --
    #    فتكلفة إعادة الترتيب هذه ضئيلة عمليًا.
    universe = exchange.get_usdt_spot_universe()
    log.info(f"عدد الأصول ضمن العالم (universe): {len(universe)}")
    log.info(f"Universe ({len(universe)}): {sorted(universe)}")

    breadth = get_or_refresh_breadth(exchange, universe, cache)
    log.info(f"Market Breadth: {breadth['breadth_pct']:.1f}% ({breadth['status']})")
    try:
        cache.level_cache.refresh_budgeted(exchange, universe)
        run_level_alerts(exchange, state, notifier, universe, cache.level_cache)
    except ExchangeBackoffError:
        raise
    except Exception as e:
        log.warning(f"فشل تحديث/فحص المستويات: {e}")
      
    # 1) BTC Regime
    btc_1h = exchange.fetch_ohlcv_df(Config.BTC_SYMBOL, "1h", limit=Config.BTC_1H_CANDLES)
    cache.btc_1h = btc_1h   # للقراءة فقط من المحرك الجديد (لا يغيّر شيئًا في منطق SMC)
    breadth_min_recent = get_breadth_min_since(Config.RECOVERY_LOOKBACK_HOURS)
    # المقارنة بأعلى قيمة خلال الساعة الأخيرة، لا بالدورة السابقة (الـbreadth يُحدَّث كل 15 دقيقة فقط)
    now_ts = time.time()
    breadth_peak = recent_breadth_peak(cache, now_ts)
    regime = compute_btc_regime(
        btc_1h, breadth_pct=breadth["breadth_pct"], prior_breadth_pct=breadth_peak,
        breadth_min_recent=breadth_min_recent,
    )
    cache.breadth_history.append((now_ts, breadth["breadth_pct"]))  # يُضاف بعد الاستخدام

    _log_regime_if_due(regime, breadth, cache)

    if regime["shock"]:
        log.info(f"SHOCK regime ({regime['shock_reasons']}) -> NO NEW LONGS هذه الدورة.")
        # تصحيح: كانت هذه السطر مكررة (نداءان متتاليان لنفس الدالة بنفس
        # الوسائط تقريبًا) -- إزالة التكرار + استخدام breadth الحقيقي المحسوب
        # أعلاه بدل placeholder ثابت {"breadth_pct": 0.0, "status": "UNKNOWN"}
        update_pending_setups(exchange, state, notifier, regime, breadth, df_15m_cache, cache)
        notifier.update_state(regime, breadth, 0, 0)
        # المحرك الجديد مستقل عن بوابة SMC: يعمل حتى أثناء SHOCK (استراتيجية Capitulation مصمَّمة لما بعد الانهيار)
        run_buy_engine_safely(cache, universe, regime, breadth, df_15m_cache)
        return
    if not regime["trend_ok"] or not regime["vol_regime_ok"]:
        log.info("BTC regime غير مقبول -> تخطي البحث عن setups جديدة هذه الدورة.")

    # 2) تحديث الـpending setups أولًا
    update_pending_setups(exchange, state, notifier, regime, breadth, df_15m_cache, cache)

    # 3) البحث عن setups جديدة
    macro_blocked = (
        regime["shock"]
        or (not regime["trend_ok"] and not regime.get("recovery_mode"))
        or not regime["vol_regime_ok"]
    )
    if regime.get("recovery_mode"):
        log.info(f"🔄 وضع التعافي مفعّل (ارتداد Breadth {regime.get('breadth_rebound_pp'):.1f} نقطة) -> يستمر المسح.")
      
    if macro_blocked and not Config.ALLOW_HIGH_RISK_MACRO_SIGNALS:
        log.info("بيئة السوق غير مقبولة (BTC/Breadth) -> لا setups جديدة هذه الدورة.")
        if getattr(Config, "REVERSAL_ALLOW_BAD_MACRO", False):
            scan_for_reversals(exchange, state, notifier, universe, df_15m_cache, regime, breadth, cache)
    else:
        if macro_blocked:
            log.info("بيئة السوق معاكسة -- يستمر المسح وستُصنَّف الإشارات HIGH RISK.")
        scan_for_new_setups(exchange, state, notifier, universe, df_15m_cache, cache)
        scan_for_reversals(exchange, state, notifier, universe, df_15m_cache, regime, breadth, cache)
      
    # تحديث الحالة المخزنة للرد على الأوامر
    pending_count = len(state.data.get("pending_setups", {}))
    now = time.time()
    cooldown_count = sum(1 for exp in state.data.get("sent_signals", {}).values() if exp > now)
    notifier.update_state(regime, breadth, pending_count, cooldown_count)

    # 4) محرك Spot Buy المستقل: يعمل دائمًا بالتوازي (حتى لو لم تظهر أي إشارة SMC أو كانت بوابة SMC مغلقة)
    run_buy_engine_safely(cache, universe, regime, breadth, df_15m_cache)


def _maybe_send_cycle_summary(state, notifier, cache: RuntimeCache) -> None:
    if cache.cycle_count % max(1, CYCLE_SUMMARY_INTERVAL_CYCLES) != 0:
        return
    now = time.time()
    pending_count = len(state.data.get("pending_setups", {}))
    cooldown_count = sum(1 for exp in state.data.get("sent_signals", {}).values() if exp > now)
    notifier.send_cycle_summary(pending_count, cooldown_count)


def main():
    exchange = ExchangeClient()
    
    signal_chat = Config.TELEGRAM_CHAT_ID or Config.TELEGRAM_SIGNAL_CHAT_ID
    state_chat = Config.TELEGRAM_STATE_CHAT_ID or Config.TELEGRAM_CHAT_ID
    
    if not signal_chat:
        log.warning("⚠️ TELEGRAM_CHAT_ID و TELEGRAM_SIGNAL_CHAT_ID فارغان! لن تُرسل إشارات الشراء.")
    if not state_chat:
        log.warning("⚠️ TELEGRAM_STATE_CHAT_ID و TELEGRAM_CHAT_ID فارغان! لن تُرسل تقارير المتابعة.")
        state_chat = state_chat or signal_chat
    
    notifier = TelegramNotifier(Config.TELEGRAM_BOT_TOKEN, signal_chat, state_chat)
    _auto_trade_setup(notifier)
    
    notifier.start_polling()
    log.info("🔄 تم تفعيل الاستماع للأوامر (/regime, /breadth, /watch, /open, /state)")
    
    state = StateStore(Config.STATE_FILE)
    notifier.watch_fn = lambda: format_watch_list(state)
    notifier.open_fn = format_open_trades
    notifier.stats_fn = format_strategy_stats
    cache = RuntimeCache()
    ensure_schema()
    ensure_trades_schema()
    cache.buy_engine = build_buy_engine(exchange, state, notifier, cache)
  
    log.info("=" * 60)
    log.info("ICT Buy Algorithm Bot — بدء التشغيل")
    log.info(f"Market Breadth cache: {BREADTH_CACHE_SECONDS}s | ملخص دوري كل {CYCLE_SUMMARY_INTERVAL_CYCLES} دورة")
    log.info("⚠️  هذه الاستراتيجية 'research specification' غير مُثبتة الربحية بعد.")
    log.info("    يجب إجراء Backtest / Walk-Forward قبل استخدامها بأموال حقيقية.")
    log.info("=" * 60)

    while True:
        try:
            scan_cycle(exchange, state, notifier, cache)
        except ExchangeBackoffError as e:
            sleep_for = max(e.remaining_seconds, 30) + 15
            log.error(f"⏸️  تهدئة إجبارية بسبب حظر Binance -- نوم {sleep_for:.0f} ثانية قبل المحاولة القادمة.")
            time.sleep(sleep_for)
            continue
        except Exception as e:
            log.exception(f"خطأ غير متوقع في دورة الفحص: {e}")
        time.sleep(Config.SCAN_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
