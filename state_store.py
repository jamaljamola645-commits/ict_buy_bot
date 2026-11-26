"""
state_store.py
===============
تخزين الحالة عبر دورات الفحص (scan cycles) في Neon (جدول bot_state، صف واحد JSONB):
  - pending_setups : setups بانتظار الـretracement داخل الـFVG (مع صلاحية/إلغاء).
  - sent_signals   : cooldown لكل رمز بعد إرسال إشارة، لتفادي التكرار.

هذا يسمح للبوت بالاستمرار من حيث توقف بعد إعادة التشغيل.

تعديل توفير الـCompute:
  - كل الحفظ الحرج (setup جديد/محذوف، إشارة أُرسلت، cooldown، dedup) يبقى فوريًا كما كان.
  - الاستثناء الوحيد: تحديث setup معلّق تغيّر فيه عدّاد الانتظار فقط (candles_waited /
    last_evaluated_candle_ts) -- يحدث كل 15 دقيقة لكل setup -- فيُؤجَّل ويُكتب مرة لكل نافذة
    زمنية (30 دقيقة افتراضيًا) أو مع أول حفظ حرج أو عند إيقاف البوت. الحالة المحفوظة تبقى
    متسقة دائمًا لأن العدّادين يتراجعان معًا، ومنطق catch-up يعيد معالجة الشموع الناقصة.
"""

from __future__ import annotations
import json
import os
import time
from dataclasses import dataclass, asdict, field

import logging
import psycopg2
from psycopg2.extras import Json

import neon_utils as _nu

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

# حقول "تقدّم الانتظار" فقط: تغيّرها وحده لا يستحق إيقاظ قاعدة البيانات
_PROGRESS_KEYS = {"candles_waited", "last_evaluated_candle_ts"}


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
        self._degraded = False
        self.data = self._load()
        self._last_saved = self._dump()
        self._last_saved_slot = _nu.current_slot()
        self._dirty = False
        _nu.register_flush(self.flush)   # كتابة أي حالة مؤجَّلة عند إيقاف البوت

    def _dump(self) -> str:
        return json.dumps(self.data, default=str, sort_keys=True)

    def _load(self) -> dict:
        # عمدًا بلا try/except: إن تعذّرت القراءة يتوقف البوت بدل أن يبدأ بحالة فارغة
        # ثم يكتبها فوق الحالة الحقيقية في Neon (Render سيعيد تشغيله ويُعيد المحاولة).
        # استثناء اختياري: ALLOW_DB_DEGRADED=1 يسمح بالتشغيل بحالة فارغة في الذاكرة عند تعذّر Neon
        # (مثلًا تجاوز الحصة). في هذا الوضع لا يُكتب أي شيء إلى Neon إطلاقًا، فلا تُمسح الحالة الحقيقية؛
        # أعد تشغيل البوت بعد عودة القاعدة ليحمّل حالته المحفوظة.
        try:
            _nu.count_connection("state.load")
            conn = psycopg2.connect(_DATABASE_URL, connect_timeout=10)
            try:
                with conn:
                    with conn.cursor() as cur:
                        cur.execute(_STATE_SCHEMA_SQL)
                        cur.execute("SELECT value FROM bot_state WHERE key = %s", (_STATE_KEY,))
                        row = cur.fetchone()
            finally:
                conn.close()
        except Exception as e:
            if os.getenv("ALLOW_DB_DEGRADED", "0") != "1":
                raise
            self._degraded = True
            log.error(f"🚨 وضع متدهور: تعذّر تحميل الحالة من Neon ({e}). التشغيل بحالة فارغة بلا حفظ حتى إعادة التشغيل.")
            return {"pending_setups": {}, "sent_signals": {}}
        return row[0] if row else {"pending_setups": {}, "sent_signals": {}}

    def save(self, force: bool = True) -> None:
        """force=True (الافتراضي): كتابة فورية كما كان دائمًا. force=False: قد تُؤجَّل لنهاية النافذة الزمنية."""
        if self._degraded:
            return   # لا نكتب فوق الحالة الحقيقية في Neon أبدًا
        payload = self._dump()
        if payload == self._last_saved:
            self._dirty = False
            return   # لا تغيير فعلي: نتجنب اتصالًا وكتابة غير لازمين
        if not force and self._last_saved_slot == _nu.current_slot():
            self._dirty = True   # تُكتب مع أول حفظ حرج أو عند بدء النافذة التالية أو عند الإيقاف
            return
        try:
            _nu.count_connection("state.save")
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
            self._last_saved_slot = _nu.current_slot()
            self._dirty = False
        except Exception as e:
            log.warning(f"⚠️ فشل حفظ الحالة في Neon: {e}")

    def flush(self) -> None:
        """يكتب أي حالة مؤجَّلة (يُستدعى عند الإيقاف)."""
        if self._dirty:
            self.save(force=True)

    # ---- Pending setups ----
    def add_pending_setup(self, setup: PendingSetup) -> None:
        self.data["pending_setups"][setup.symbol] = asdict(setup)
        self.save()

    @staticmethod
    def _is_progress_only(old, new: dict) -> bool:
        """True إن كان الفرق الوحيد بين النسختين هو عدّاد الانتظار/آخر شمعة مُقيَّمة."""
        if not isinstance(old, dict):
            return False
        try:
            for k in set(new) | set(old):
                if k in _PROGRESS_KEYS:
                    continue
                if old.get(k) != new.get(k):
                    return False
            return True
        except Exception:
            return False   # عند أي شك: احفظ فورًا (السلوك القديم)

    def update_pending_setup(self, setup: PendingSetup) -> None:
        new = asdict(setup)
        old = self.data["pending_setups"].get(setup.symbol)
        self.data["pending_setups"][setup.symbol] = new
        self.save(force=not self._is_progress_only(old, new))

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
