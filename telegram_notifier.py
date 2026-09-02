"""
telegram_notifier.py
=====================
إرسال كل أحداث دورة حياة الـsetup إلى Telegram، بحيث تصبح مجموعة المتابعة
لوحة تحكم حيّة بدل الاعتماد على قراءة bot_state.json يدويًا:

  🆕 setup جديد          -> send_new_setup()
  ✅ إشارة شراء مُفعّلة   -> send_signal()
  ⚠️ وصل للدخول لكن رُفض -> send_rejected()
  ❌ إلغاء الـsetup       -> send_cancel()
  ⏰ انتهاء صلاحية الـsetup -> send_expire()
  📊 ملخص دوري            -> send_cycle_summary()

ملف bot_state.json المحلي يبقى موجودًا كنسخة احتياطية (يُدار في state_store.py
دون أي تغيير) -- هذا الملف فقط يضيف قناة الإشعارات الحيّة فوقه.
"""

from __future__ import annotations
import logging
import requests

log = logging.getLogger("ICT-Buy-Bot.telegram")


class TelegramNotifier:
    def __init__(self, bot_token: str, signal_chat_id: str, state_chat_id: str):
        self.bot_token = bot_token
        self.signal_chat_id = signal_chat_id
        self.state_chat_id = state_chat_id
        self.api_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"

    def send_text(self, chat_id: str, text: str) -> bool:
        """إرسال رسالة إلى معرف محدد."""
        if not self.bot_token or not chat_id:
            log.warning("Telegram غير مُهيأ (توكن أو معرف مفقود) -- تم تجاوز الإرسال.")
            log.info(f"[Telegram-disabled] {text}")
            return False
        try:
            resp = requests.post(
                self.api_url,
                data={"chat_id": chat_id, "text": text, "parse_mode": "HTML"},
                timeout=10,
            )
            resp.raise_for_status()
            return True
        except Exception as e:
            log.error(f"فشل إرسال رسالة Telegram: {e}")
            return False

    # ------------------------------------------------------------------
    # 🟢 إشارة شراء نهائية مقبولة (ترسل إلى قروب الإشارات)
    # ------------------------------------------------------------------
    def send_signal(self, signal: dict) -> bool:
        return self.send_text(self.signal_chat_id, self._format_signal(signal))

    @staticmethod
    def _format_signal(s: dict) -> str:
        rating_emoji = {
            "PREMIUM": "🟣",
            "STRONG": "🟢",
            "MODERATE": "🟡",
            "WEAK": "🟠",
        }.get(s.get("rating"), "⚪")

        return (
            f"{rating_emoji} <b>BUY SIGNAL — {s['symbol']}</b>\n"
            f"التقييم: <b>{s['rating']}</b> ({s['score']}/100)\n\n"
            f"Entry: <code>{s['entry']:.6f}</code>\n"
            f"Stop Loss: <code>{s['sl']:.6f}</code>\n"
            f"TP1 (1R, إغلاق {s['tp1_close_pct']:.0f}%): <code>{s['tp1']:.6f}</code>\n"
            f"TP2 (أقرب سيولة معاكسة): <code>{s['tp2']:.6f}</code>\n\n"
            f"Net RR: {s['net_rr']:.2f}\n"
            f"Expected Value: {s['ev']:.3f}R\n\n"
            f"Entry Zone: {s.get('entry_zone_type', 'FVG')}\n"
            f"Sweep penetration: {s['sweep_penetration_atr']:.2f} ATR\n"
            f"Displacement body: {s['displacement_body_atr']:.2f} ATR\n"
            f"RVOL: {s['rvol'] if s['rvol'] is not None else 'N/A'}\n"
            f"BTC Regime: {s['btc_regime_status']} | Market Breadth: {s['breadth_pct']:.1f}%\n\n"
            f"⚠️ إشارة بحثية آلية وفق مواصفات استراتيجية غير مُثبتة الربحية بعد "
            f"(تتطلب Backtest/Walk-Forward قبل التداول الحقيقي)."
        )

    # ------------------------------------------------------------------
    # 🆕 setup جديد (ترسل إلى قروب المتابعة)
    # ------------------------------------------------------------------
    def send_new_setup(self, symbol: str, setup, sweep: dict | None = None, displacement: dict | None = None) -> bool:
        extra = ""
        if sweep and displacement:
            extra = (
                f"\nSweep: {sweep.get('penetration_atr', 0):.2f} ATR | "
                f"Displacement: {displacement.get('body_atr_ratio', 0):.2f} ATR"
            )
        text = (
            f"🆕 <b>{symbol}</b>: Setup جديد\n"
            f"Entry: <code>{setup.entry_price:.6f}</code> | SL: <code>{setup.sl:.6f}</code>\n"
            f"{setup.zone_type}: <code>{setup.zone_low:.6f} - {setup.zone_high:.6f}</code>"
            f"{extra}\n"
            f"⏳ ينتظر الارتداد (حتى {setup.expires_after_candles} شموع)"
        )
        return self.send_text(self.state_chat_id, text)

    # ------------------------------------------------------------------
    # ❌ إلغاء / ⏰ انتهاء صلاحية (ترسل إلى قروب المتابعة)
    # ------------------------------------------------------------------
    def send_cancel(self, symbol: str, reason_ar: str) -> bool:
        return self.send_text(self.state_chat_id, f"❌ <b>{symbol}</b>: تم الإلغاء\nالسبب: {reason_ar}")

    def send_expire(self, symbol: str, reason_ar: str) -> bool:
        return self.send_text(self.state_chat_id, f"⏰ <b>{symbol}</b>: انتهت الصلاحية\n{reason_ar}")

    # ------------------------------------------------------------------
    # ⚠️ تحقق الـretracement لكن رُفضت الإشارة (ترسل إلى قروب المتابعة)
    # ------------------------------------------------------------------
    def send_rejected(self, symbol: str, reason_ar: str, details: str = "") -> bool:
        text = f"⚠️ <b>{symbol}</b>: وصل السعر لمنطقة الدخول لكن رُفضت الإشارة\nالسبب: {reason_ar}"
        if details:
            text += f"\n({details})"
        return self.send_text(self.state_chat_id, text)

    # ------------------------------------------------------------------
    # 📊 ملخص دوري (ترسل إلى قروب المتابعة)
    # ------------------------------------------------------------------
    def send_cycle_summary(self, pending_count: int, cooldown_count: int) -> bool:
        return self.send_text(
            self.state_chat_id,
            f"📊 عدد الصفقات قيد المراقبة: {pending_count} | عدد العملات في كول داون: {cooldown_count}"
        )
