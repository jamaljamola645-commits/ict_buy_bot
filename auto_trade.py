"""ربط إشارات البوت بالتنفيذ على Binance. كل فشل هنا يُسجَّل ويُبلَّغ عنه ولا يوقف البوت."""
import os, time, logging, threading
from concurrent.futures import ThreadPoolExecutor
import binance_exec as bx
from config import Config

log = logging.getLogger("auto_trade")

_notifier = None
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="auto_trade")  # تنفيذ متسلسل بلا سباق
_hk_started = False


def set_notifier(notifier):
    global _notifier
    _notifier = notifier


def _say(text):
    log.info(text)
    try:
        if _notifier is not None:
            _notifier.send_text(_notifier.state_chat_id, text)
    except Exception:
        log.exception("فشل إرسال إشعار التنفيذ")


def enabled():
    return os.getenv("AUTO_TRADE") == "1"


def submit(trade: dict):
    """يُستدعى من add_trade بعد إرسال الإشارة. لا يحجب دورة الفحص."""
    if enabled():
        _pool.submit(_execute, dict(trade))


def _open_symbols():
    """الرموز التي لديها أوامر مفتوحة ضمن قوائم أوامر. لا تحتاج ذاكرة وتصمد لإعادة التشغيل."""
    return {o["symbol"] for o in bx.open_orders() if o.get("orderListId", -1) != -1}


def _trade_size(t: dict) -> float:
    """حجم أصغر للوقف الأوسع من SIZE_REF_SL_PCT؛ لا يزيد أبداً عن TRADE_USDT."""
    base = float(os.getenv("TRADE_USDT", "50"))
    sl_pct = (float(t["entry"]) - float(t["sl"])) / float(t["entry"]) * 100.0
    if sl_pct <= 0:
        return base
    return base * min(1.0, Config.SIZE_REF_SL_PCT / sl_pct)


def _execute(t: dict):
    try:
        symbol = str(t["symbol"]).replace("/", "").upper()
        busy = _open_symbols()
        if symbol in busy:
            _say(f"⏭️ [{bx.ENV}] تخطي {symbol}: توجد صفقة مفتوحة عليه")
            return
        limit = int(os.getenv("MAX_OPEN_TRADES", "0"))      # 0 = بلا حد
        if limit and len(busy) >= limit:
            _say(f"⏭️ [{bx.ENV}] تخطي {symbol}: بلغنا الحد الأقصى للصفقات المتزامنة")
            return
        r = bx.place_signal_trade(symbol, t["entry"], t["sl"], t.get("tp1"), t.get("tp2"),
                                  _trade_size(t))
        _say(f"🤖 [{bx.ENV}] أمر شراء Limit {r['symbol']}\n"
             f"دخول: {r['entry']} | كمية: {r['qty']}\n"
             f"وقف: {r['stop']} | أهداف: {', '.join(r['targets'])}\n"
             f"قوائم الأوامر: {r['orderListIds']}")
    except Exception as e:
        log.exception("auto_trade failed")
        _say(f"⚠️ [{bx.ENV}] فشل تنفيذ {t.get('symbol')}: {e}")


def _cancel_stale():
    """يلغي أوامر الدخول التي لم تُنفَّذ خلال المهلة (الحالة NEW فقط)."""
    ttl_ms = int(os.getenv("ENTRY_TTL_MIN", "30")) * 60 * 1000
    now = int(time.time() * 1000)
    cancelled, seen = [], set()
    for o in bx.open_orders():
        lid = o.get("orderListId", -1)
        if (o["side"] == "BUY" and lid != -1 and o["status"] == "NEW"
                and now - o["time"] > ttl_ms and (o["symbol"], lid) not in seen):
            seen.add((o["symbol"], lid))
            bx.cancel_list(o["symbol"], lid)
            cancelled.append(f"{o['symbol']}#{lid}")
    return cancelled


def _housekeeping(every_sec=30):
    while True:
        try:
            done = _cancel_stale()
            if done:
                _say(f"🧹 [{bx.ENV}] أُلغيت أوامر دخول منتهية المهلة: {', '.join(done)}")
        except Exception:
            log.exception("housekeeping failed")
        try:
            if getattr(Config, "BREAKEVEN_MODE", "NONE") == "IMMEDIATE":
                for msg in bx.move_stops_to_breakeven(getattr(Config, "BREAKEVEN_OFFSET_PCT", 0.25)):
                    _say(f"[{bx.ENV}] {msg}")
        except Exception:
            log.exception("breakeven failed")
        time.sleep(every_sec)


def start_housekeeping():
    global _hk_started
    if enabled() and not _hk_started:
        _hk_started = True
        threading.Thread(target=_housekeeping, daemon=True, name="auto_trade_hk").start()
