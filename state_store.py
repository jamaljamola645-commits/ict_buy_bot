"""
state_store.py
===============
تخزين الحالة عبر دورات الفحص (scan cycles) بشكل بسيط عبر JSON على القرص:
  - pending_setups : setups بانتظار الـretracement داخل الـFVG (مع صلاحية/إلغاء).
  - sent_signals   : cooldown لكل رمز بعد إرسال إشارة، لتفادي التكرار.

هذا يسمح للبوت بالاستمرار من حيث توقف بعد إعادة التشغيل.
"""

from __future__ import annotations
import json
import os
import time
from dataclasses import dataclass, asdict, field


@dataclass
class PendingSetup:
    symbol: str
    swing_low: float
    sweep_low: float
    fvg_low: float
    fvg_high: float
    entry_price: float
    sl: float
    atr_at_detection: float
    created_at_ts: float
    expires_after_candles: int
    candles_waited: int = 0
    status: str = "WAITING_RETRACEMENT"  # WAITING_RETRACEMENT | TRIGGERED | CANCELLED | EXPIRED
    # يبقى True بمجرد أن يلمس السعر منطقة الدخول ولو مرة واحدة (حتى لو ارتد
    # السعر بعدها)، حتى لا نطلب "لمس منطقة الدخول" مجددًا وننتظر فقط تأكيد
    # السعر (Rejection Wick / Micro MSS) على الشموع التالية. القيمة الافتراضية
    # False تجعل الحقل متوافقًا مع أي bot_state.json محفوظ من نسخة سابقة.
    retracement_touched: bool = False


class StateStore:
    def __init__(self, path: str = "bot_state.json"):
        self.path = path
        self.data = self._load()

    def _load(self) -> dict:
        if os.path.exists(self.path):
            try:
                with open(self.path, "r") as f:
                    return json.load(f)
            except (json.JSONDecodeError, OSError):
                pass
        return {"pending_setups": {}, "sent_signals": {}}

    def save(self) -> None:
        tmp_path = self.path + ".tmp"
        with open(tmp_path, "w") as f:
            json.dump(self.data, f, indent=2)
        os.replace(tmp_path, self.path)

    # ---- Pending setups ----
    def add_pending_setup(self, setup: PendingSetup) -> None:
        self.data["pending_setups"][setup.symbol] = asdict(setup)
        self.save()

    def update_pending_setup(self, setup: PendingSetup) -> None:
        self.data["pending_setups"][setup.symbol] = asdict(setup)
        self.save()

    def remove_pending_setup(self, symbol: str) -> None:
        if symbol in self.data["pending_setups"]:
            del self.data["pending_setups"][symbol]
            self.save()

    def get_pending_setup(self, symbol: str) -> PendingSetup | None:
        d = self.data["pending_setups"].get(symbol)
        return PendingSetup(**d) if d else None

    def all_pending_setups(self) -> dict:
        return {sym: PendingSetup(**d) for sym, d in self.data["pending_setups"].items()}

    # ---- Cooldown ----
    def mark_signal_sent(self, symbol: str, cooldown_minutes: int) -> None:
        self.data["sent_signals"][symbol] = time.time() + cooldown_minutes * 60
        self.save()

    def is_in_cooldown(self, symbol: str) -> bool:
        expiry = self.data["sent_signals"].get(symbol)
        return expiry is not None and time.time() < expiry
