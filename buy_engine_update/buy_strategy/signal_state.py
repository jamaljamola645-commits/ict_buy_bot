"""
buy_strategy/signal_state.py
============================
حالة المحرك الجديد (منع التكرار، فترات التهدئة، العدّاد اليومي، آخر شمعة فُحصت لكل رمز).
تُحفظ داخل StateStore تحت مفتاح مستقل "buy_engine" فلا تتقاطع مع مفاتيح SMC
(pending_setups / sent_signals / recently_expired / level_alerts / reversal_seen).

يعمل مع أي كائن يملك .data (dict) و.save() -- فيمكن اختباره بدون قاعدة بيانات.
"""

from __future__ import annotations

import time

SECTION = "buy_engine"


def make_signal_id(symbol: str, strategy: str, candle_ts: str, timeframe: str = "15m", direction: str = "LONG") -> str:
    """معرف فريد: العملة + الاستراتيجية + الاتجاه + إطار الدخول + شمعة الإنشاء."""
    return f"{symbol}|{strategy}|{direction}|{timeframe}|{candle_ts}"


class BuyStateManager:
    def __init__(self, store, cfg, clock=time.time):
        self.store = store
        self.cfg = cfg
        self.clock = clock

    # ---- الوصول للقسم ----
    def section(self) -> dict:
        sec = self.store.data.setdefault(SECTION, {})
        for k in ("sent_ids", "cancelled_ids", "cooldowns", "last_eval"):
            sec.setdefault(k, {})
        sec.setdefault("daily", {"date": "", "signals": 0})
        return sec

    def _today(self) -> str:
        return time.strftime("%Y-%m-%d", time.gmtime(self.clock()))

    # ---- منع التكرار ----
    def is_duplicate(self, signal_id: str) -> bool:
        """مرسَلة أو مُلغاة سابقًا (لا تُعاد كإشارة جديدة)."""
        sec, now = self.section(), self.clock()
        for k in ("sent_ids", "cancelled_ids"):
            exp = sec[k].get(signal_id)
            if exp is not None and now < exp:
                return True
        return False

    def in_cooldown(self, symbol: str, strategy: str) -> bool:
        exp = self.section()["cooldowns"].get(f"{symbol}|{strategy}")
        return exp is not None and self.clock() < exp

    def mark_sent(self, signal_id: str, symbol: str, strategy: str) -> None:
        sec, now = self.section(), self.clock()
        sec["sent_ids"][signal_id] = now + self.cfg.SIGNAL_ID_TTL_HOURS * 3600
        minutes = self.cfg.COOLDOWN_MINUTES.get(strategy, 240)
        sec["cooldowns"][f"{symbol}|{strategy}"] = now + minutes * 60
        self._roll_daily(sec)
        sec["daily"]["signals"] += 1

    def mark_cancelled(self, signal_id: str) -> None:
        sec = self.section()
        sec["cancelled_ids"][signal_id] = self.clock() + self.cfg.SIGNAL_ID_TTL_HOURS * 3600

    # ---- العدّاد اليومي (UTC) ----
    def _roll_daily(self, sec: dict) -> None:
        today = self._today()
        if sec["daily"].get("date") != today:
            sec["daily"] = {"date": today, "signals": 0}

    def signals_today(self) -> int:
        sec = self.section()
        self._roll_daily(sec)
        return int(sec["daily"]["signals"])

    # ---- آخر شمعة 15M فُحصت لكل رمز (epoch بالثواني) ----
    def last_eval(self, symbol: str) -> int:
        return int(self.section()["last_eval"].get(symbol, 0))

    def set_last_eval(self, symbol: str, candle_epoch: int) -> None:
        self.section()["last_eval"][symbol] = int(candle_epoch)

    # ---- لقطة السوق ----
    def set_market(self, regime: str, reasons: list) -> None:
        self.section()["market"] = {"regime": regime, "reasons": list(reasons), "ts": self.clock()}

    def last_regime(self) -> str | None:
        return (self.section().get("market") or {}).get("regime")

    # ---- تنظيف + حفظ ----
    def prune(self) -> None:
        sec, now = self.section(), self.clock()
        for k in ("sent_ids", "cancelled_ids", "cooldowns"):
            for key in [x for x, exp in sec[k].items() if exp <= now]:
                del sec[k][key]

    def commit(self) -> None:
        self.prune()
        self.store.save()
