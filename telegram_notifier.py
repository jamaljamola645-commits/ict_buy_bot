"""
telegram_notifier.py
=====================
إرسال إشارات الشراء (وتنبيهات النظام) إلى Telegram عبر Bot API مباشرة
(بدون مكتبات خارجية إضافية -- فقط requests).
"""

from __future__ import annotations
import logging
import requests

log = logging.getLogger("ICT-Buy-Bot.telegram")


class TelegramNotifier:
    def __init__(self, bot_token: str, chat_id: str):
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.api_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"

    def send_text(self, text: str) -> bool:
        if not self.bot_token or not self.chat_id:
            log.warning("Telegram غير مُهيأ (TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID فارغة) -- تم تجاوز الإرسال.")
            log.info(f"[Telegram-disabled] {text}")
            return False
        try:
            resp = requests.post(
                self.api_url,
                data={"chat_id": self.chat_id, "text": text, "parse_mode": "HTML"},
                timeout=10,
            )
            resp.raise_for_status()
            return True
        except Exception as e:
            log.error(f"فشل إرسال رسالة Telegram: {e}")
            return False

    def send_signal(self, signal: dict) -> bool:
        return self.send_text(self._format_signal(signal))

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
            f"Sweep penetration: {s['sweep_penetration_atr']:.2f} ATR\n"
            f"Displacement body: {s['displacement_body_atr']:.2f} ATR\n"
            f"RVOL: {s['rvol'] if s['rvol'] is not None else 'N/A'}\n"
            f"BTC Regime: {s['btc_regime_status']} | Market Breadth: {s['breadth_pct']:.1f}%\n\n"
            f"⚠️ إشارة بحثية آلية وفق مواصفات استراتيجية غير مُثبتة الربحية بعد "
            f"(تتطلب Backtest/Walk-Forward قبل التداول الحقيقي)."
        )
