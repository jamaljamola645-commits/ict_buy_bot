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

import logging
import psycopg2
from psycopg2.extras import Json

log = logging.getLogger("ICT-Buy-Bot.state_store")
_DATABASE_URL = os.getenv("DATABASE_URL", "")
_STATE_KEY = "main"
_STATE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS bot_state (
    key TEXT PRIMARY KEY,
    value JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

@dataclass
class PendingSetup:
    symbol: str
    swing_low: float
    sweep_low: float
    # ملاحظة توافق: أسماء الحقلين fvg_low/fvg_high أُبقيت كما هي (رغم أن منطقة
    # الدخول قد تكون الآن FVG أو Order Block أو OTE) حتى يبقى bot_state.json
    # المحفوظ من أي نسخة سابقة قابلًا للقراءة دون أي تعديل يدوي أو كسر عند
    # إعادة التشغيل. استخدم الخاصيتين zone_low/zone_high أدناه في الكود الجديد
    # لوضوح أكبر -- كلاهما يشيران لنفس القيمتين.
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
    # نوع منطقة الدخول المُستخدمة لهذا الـsetup: FVG | OB | OTE. القيمة
    # الافتراضية "FVG" متوافقة تلقائيًا مع أي setup محفوظ من قبل إضافة
    # Order Block/OTE (كانت جميعها FVG أصلًا).
    zone_type: str = "FVG"

    # جديد: يُستخدم فقط لمنع عدّ نفس الشمعة أكثر من مرة عبر دورات مسح متعددة
    # (انظر التعليق في entry_engine.py). None افتراضيًا لتوافق bot_state.json القديم.
    last_evaluated_candle_ts: object = None

    # جديد: لقطة كاملة لـsweep/displacement/zone وقت الاكتشاف -- تُستخدم عند
    # TRIGGER بدل إعادة مسح السوق (كانت قد تكتشف حدثًا مختلفًا كليًا). {}
    # افتراضيًا لتوافق bot_state.json قديم (يُفعَّل fallback آمن تلقائيًا حينها).
    detection_snapshot: dict = field(default_factory=dict)

    @property
    def zone_low(self) -> float:
        return self.fvg_low

    @property
    def zone_high(self) -> float:
        return self.fvg_high


class StateStore:
    def __init__(self, path: str = "bot_state.json"):
        self.path = path   # يُبقى للتوافق فقط -- الحالة تُحفظ الآن في Neon
        self.data = self._load()
        self._last_saved = self._dump()

    def _dump(self) -> str:
        return json.dumps(self.data, default=str, sort_keys=True)

    def _load(self) -> dict:
        # عمدًا بلا try/except: إن تعذّرت القراءة يتوقف البوت بدل أن يبدأ بحالة فارغة
        # ثم يكتبها فوق الحالة الحقيقية في Neon (Render سيعيد تشغيله ويُعيد المحاولة).
        conn = psycopg2.connect(_DATABASE_URL, connect_timeout=10)
        try:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(_STATE_SCHEMA_SQL)
                    cur.execute("SELECT value FROM bot_state WHERE key = %s", (_STATE_KEY,))
                    row = cur.fetchone()
        finally:
            conn.close()
        return row[0] if row else {"pending_setups": {}, "sent_signals": {}}

    def save(self) -> None:
        payload = self._dump()
        if payload == self._last_saved:
            return   # لا تغيير فعلي: نتجنب اتصالًا وكتابة غير لازمين
        try:
            conn = psycopg2.connect(_DATABASE_URL, connect_timeout=10)
            try:
                with conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """INSERT INTO bot_state (key, value, updated_at)
                               VALUES (%s, %s, now())
                               ON CONFLICT (key) DO UPDATE
                               SET value = EXCLUDED.value, updated_at = now()""",
                            (_STATE_KEY, Json(self.data, dumps=lambda o: json.dumps(o, default=str))),
                        )
            finally:
                conn.close()
            self._last_saved = payload
        except Exception as e:
            log.warning(f"⚠️ فشل حفظ الحالة في Neon: {e}")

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

    # ---- Recently-expired dedup ----
    # منفصل تمامًا عن sent_signals (ذاك خاص بإشارة شراء مؤكدة أُرسلت فعليًا).
    # هذا يمنع فقط إعادة إعلان نفس حدث Sweep+Displacement فور انتهاء صلاحيته مباشرة.
    def mark_setup_expired(self, symbol: str, swing_low: float, sweep_low: float, cooldown_minutes: int) -> None:
        self.data.setdefault("recently_expired", {})
        self.data["recently_expired"][symbol] = {
            "swing_low": swing_low,
            "sweep_low": sweep_low,
            "expiry_ts": time.time() + cooldown_minutes * 60,
        }
        self.save()
      
    # ---- Level alerts dedup ----
    def was_level_alerted(self, key: str) -> bool:
        exp = self.data.get("level_alerts", {}).get(key)
        return exp is not None and time.time() < exp

    def mark_level_alerted(self, key: str, cooldown_minutes: int) -> None:
        d = self.data.setdefault("level_alerts", {})
        now = time.time()
        for k in [k for k, v in d.items() if v <= now]:   # تنظيف المنتهي
            del d[k]
        d[key] = now + cooldown_minutes * 60
        self.save()

        # ---- Reversal dedup: آخر شمعة رفض عُولجت لكل رمز ----
    def was_reversal_seen(self, symbol: str, candle_ts: str) -> bool:
        return self.data.get("reversal_seen", {}).get(symbol) == candle_ts

    def mark_reversal_seen(self, symbol: str, candle_ts: str) -> None:
        self.data.setdefault("reversal_seen", {})[symbol] = candle_ts
        self.save()
      
    def is_same_setup_recently_expired(self, symbol: str, swing_low: float, sweep_low: float) -> bool:
        entry = self.data.get("recently_expired", {}).get(symbol)
        if not entry or time.time() >= entry["expiry_ts"]:
            return False
        tol_sw = max(1e-9, abs(swing_low) * 1e-6)
        tol_sl = max(1e-9, abs(sweep_low) * 1e-6)
        return abs(entry["swing_low"] - swing_low) < tol_sw and abs(entry["sweep_low"] - sweep_low) < tol_sl
