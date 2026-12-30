"""
telegram_notifier.py
====================
إرسال كل أحداث دورة حياة الـsetup إلى Telegram، بالإضافة إلى استقبال الأوامر
والرد عليها (/regime, /breadth, /watch) عبر Polling.

ملف bot_state.json المحلي يبقى موجودًا كنسخة احتياطية (يُدار في state_store.py
دون أي تغيير) -- هذا الملف فقط يضيف قناة الإشعارات الحيّة فوقه.
"""

from __future__ import annotations
import logging
import requests
import time
import threading
from typing import Optional

log = logging.getLogger("ICT-Buy-Bot.telegram")

_MACRO_WARNING_AR = {
    "btc_shock": "صدمة هبوط في البيتكوين (BTC Shock)",
    "btc_trend_not_ok": "اتجاه البيتكوين غير مناسب",
    "btc_volatility_not_ok": "تقلب البيتكوين خارج النطاق المقبول",
    "breadth_weak": "اتساع السوق ضعيف (أقل من 40%) -- سوق هابط عمومًا",
    "low_liquidity": "سيولة العملة ضعيفة (حجم/سبريد/عمق)",
    "htf_counter_trend": "هيكل العملة على 4H هابط/غير صاعد (انعكاس ضد الاتجاه الأكبر)",
}
class TelegramNotifier:
    def __init__(self, bot_token: str, signal_chat_id: str, state_chat_id: str):
        self.bot_token = bot_token
        self.signal_chat_id = signal_chat_id
        self.state_chat_id = state_chat_id
        self.api_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        self.get_updates_url = f"https://api.telegram.org/bot{bot_token}/getUpdates"
        
        # تخزين آخر القيم للرد على الأوامر
        self._last_regime: Optional[dict] = None
        self._last_breadth: Optional[dict] = None
        self._last_pending: int = 0
        self._last_cooldown: int = 0
        self.buy_stats_fn = None   # تضبطه main.py عند تفعيل محرك Spot Buy (أمر /buystats)
        self.watch_fn = None       # تضبطه main.py (أمر /watch)
        self.stats_fn = None       # تضبطه main.py (أمر /state)
        self.open_fn = None        # تضبطه main.py (أمر /open)
        self._offset: int = 0
        self._running = False
        self._thread: Optional[threading.Thread] = None

    def _send(self, chat_id: str, text: str, reply_to_message_id: Optional[int] = None) -> Optional[int]:
        """يرسل رسالة ويُرجع message_id، أو None عند الفشل/التعطيل."""
        if not self.bot_token or not chat_id:
            log.warning("Telegram غير مُهيأ (توكن أو معرف مفقود) -- تم تجاوز الإرسال.")
            log.info(f"[Telegram-disabled] {text}")
            return None
        payload = {"chat_id": chat_id, "text": text}
        if reply_to_message_id:
            payload["reply_to_message_id"] = reply_to_message_id
            payload["allow_sending_without_reply"] = True   # يُرسَل حتى لو حُذفت رسالة التوصية
        try:
            resp = requests.post(self.api_url, data=payload, timeout=10)
            resp.raise_for_status()
            return resp.json().get("result", {}).get("message_id")
        except Exception as e:
            log.error(f"فشل إرسال رسالة Telegram: {e}")
            return None

    def send_text(self, chat_id: str, text: str) -> bool:
        """إرسال رسالة إلى معرف محدد."""
        return self._send(chat_id, text) is not None
        
    # ------------------------------------------------------------------
    # 🟢 إشارة شراء نهائية مقبولة (ترسل إلى قروب الإشارات)
    # ------------------------------------------------------------------
    def send_signal(self, signal: dict) -> Optional[int]:
        """يُرجع message_id لرسالة التوصية (لاستخدامه كـ reply لاحقًا)."""
        if signal.get("is_buy_engine"):
            text = self._format_buy_signal(signal)
        elif signal.get("is_reversal"):
            text = self._format_reversal(signal)
        else:
            text = self._format_signal(signal)
        return self._send(self.signal_chat_id, text)

    def send_tp_hit(self, symbol: str, tp_level: str, tp_price: float,
                    reply_to_id: Optional[int], note: str = "") -> bool:
        text = f"🎯 {symbol}: تحقق {tp_level}\nالسعر: {tp_price:.6f}"
        if note:
            text += f"\n{note}"
        return self._send(self.signal_chat_id, text, reply_to_id) is not None

    def send_sl_hit(self, symbol: str, sl_price: float,
                    reply_to_id: Optional[int], breakeven: bool = False) -> bool:
        if breakeven:
            text = f"⚪ {symbol}: أُغلقت الصفقة عند سعر الدخول (Breakeven) بعد تحقق TP1\nالسعر: {sl_price:.6f}"
        else:
            text = f"🛑 {symbol}: ضُرب وقف الخسارة\nالسعر: {sl_price:.6f}"
        return self._send(self.signal_chat_id, text, reply_to_id) is not None

    def send_entry_filled(self, symbol: str, price: float, reply_to_id: Optional[int]) -> bool:
        text = f"✅ {symbol}: عاد السعر إلى مستوى الدخول ({price:.6f}) -- الصفقة مفعّلة"
        return self._send(self.signal_chat_id, text, reply_to_id) is not None

    def send_signal_missed(self, symbol: str, tp1_price: float, reply_to_id: Optional[int]) -> bool:
        text = (f"⏭️ {symbol}: فاتت الفرصة -- بلغ السعر TP1 ({tp1_price:.6f}) "
                "دون أن يعود لمستوى الدخول. لا تدخل الآن.")
        return self._send(self.signal_chat_id, text, reply_to_id) is not None

    def send_signal_unfilled_expired(self, symbol: str, entry_price: float, reply_to_id: Optional[int]) -> bool:
        text = f"⌛ {symbol}: انتهت صلاحية الإشارة دون أن يعود السعر لمستوى الدخول ({entry_price:.6f})."
        return self._send(self.signal_chat_id, text, reply_to_id) is not None
        
                        
    @staticmethod
    def _fmt(v, spec: str = ".2f", na: str = "N/A") -> str:
        """تنسيق آمن: لا ينهار إذا كانت القيمة None أو NaN."""
        return format(v, spec) if isinstance(v, (int, float)) and v == v else na
    @staticmethod   
    def _format_signal(s: dict) -> str:
        rating_emoji = {
            "PREMIUM": "🟣",
            "STRONG": "🟢",
            "MODERATE": "🟡",
            "WEAK": "🟠",
        }.get(s.get("rating"), "⚪")
        
        high_risk = bool(s.get("is_high_risk"))
        if high_risk:
            rating_emoji = "🚨"
            reasons = "، ".join(_MACRO_WARNING_AR.get(w, w) for w in (s.get("macro_warnings") or []))
            risk_header = (
                "⚠️ إشارة عالية الخطورة (HIGH RISK) ⚠️\n"
                f"السبب: {reasons}\n"
                "الإشارة اجتازت الشروط الفنية لكن بيئة السوق أو هيكل 4H أو السيولة غير مناسبة -- القرار على مسؤوليتك.\n\n"
            )
            title = "HIGH RISK BUY SIGNAL"
        elif s.get("is_recovery"):
            risk_header = (
                "🔄 إشارة في وضع تعافي السوق 🔄\n"
                "BTC لا يزال تحت EMA200 على 1H، لكن لا توجد صدمة والتقلب طبيعي واتساع السوق ارتد بقوة من قاعه.\n"
                "مخاطرة أعلى من المعتاد -- الاتجاه الأكبر لم يتأكد بعد.\n\n"
            )
            title = "BUY SIGNAL (RECOVERY)"
        else:
            risk_header = ""
            title = "BUY SIGNAL"
            
        # صفقات OTE: TP1 = قمة الموجة، وهناك TP3. غير ذلك يبقى الشكل القديم.
        fib = s.get("tp2_source") == "fib_extension"
        tp1_lbl = "قمة الموجة، حد أدنى 1R" if fib else "1R"
        if s.get("tp2_source") == "h1_structure":
            tp1_lbl = "هدف 1H، حد أدنى 1R"
        tp2_lbl = {
            "fib_extension": "امتداد -0.27، حد أدنى 2R",
            "h1_structure": "هدف 1H، حد أدنى 2R",
            "structure": "أقرب سيولة معاكسة 4H",
            "r_multiple_fallback": "بديل بمضاعف R (لا توجد سيولة بنيوية)",
        }.get(s.get("tp2_source"), "غير محدد")
        tp3_line = f"TP3 (امتداد -0.62): {s['tp3']:.6f}\n" if s.get("tp3") else ""
        zone_entry_line = f"Zone entry: {s['setup_entry_price']:.6f}\n" if s.get("setup_entry_price") else ""
        trigger_line = f"Trigger: {s.get('confirmation_method') or 'N/A'}\n"
        kl_line = f"{s['key_level_note']}\n" if s.get("key_level_note") else ""
        sweep_kl_line = f"{s['sweep_key_level_note']}\n" if s.get("sweep_key_level_note") else ""
        hist_line = f"{s['historical_low_note']}\n" if s.get("historical_low_note") else ""
        limit_note = ""
        if s.get("entry_is_limit") and s.get("market_price"):
            _gap = (s["market_price"] / s["entry"] - 1) * 100
            limit_note = (
                f"السعر الحالي: {s['market_price']:.6f} (أعلى من الدخول بـ {_gap:.2f}%)\n"
                "↳ أدخل فقط إذا عاد السعر لمستوى الدخول، ولا تلاحق السعر.\n"
            )
        return (
            f"{risk_header}{rating_emoji} {title} — {s['symbol']}\n"
            f"التقييم: {s['rating']} ({s['score']}/100)\n\n"
            f"Entry: {s['entry']:.6f}\n"
            f"{limit_note}"
            f"{zone_entry_line}"
            f"{trigger_line}"
            f"Stop Loss: {s['sl']:.6f}\n"
            f"TP1 ({tp1_lbl}, إغلاق {s['tp1_close_pct']:.0f}%): {s['tp1']:.6f}\n"
            f"TP2 ({tp2_lbl}): {s['tp2']:.6f}\n"
            f"{tp3_line}\n"
            f"Blended Net RR (بعد التكاليف): {TelegramNotifier._fmt(s.get('net_rr'))}\n"
            f"EV تقديري (للمعلومة فقط، غير مُعاير): {TelegramNotifier._fmt(s.get('ev'), '+.3f')}R"
            f" | P(win)≈{TelegramNotifier._fmt(s.get('p_win_est'), '.0%')}"
            f" | التكلفة≈{TelegramNotifier._fmt(s.get('cost_r'))}R\n\n"
            f"Entry Zone: {s.get('entry_zone_type', 'FVG')}\n"
            f"Entry Zone: {s.get('entry_zone_type', 'FVG')}\n"
            f"{kl_line}"
            f"{sweep_kl_line}"
            f"{hist_line}"
            f"Sweep penetration: {TelegramNotifier._fmt(s.get('sweep_penetration_atr'))} ATR\n"
            f"Displacement body: {TelegramNotifier._fmt(s.get('displacement_body_atr'))} ATR\n"
            f"RVOL: {TelegramNotifier._fmt(s.get('rvol'))}\n"
            f"BTC Regime: {s['btc_regime_status']} | Market Breadth: {s['breadth_pct']:.1f}%\n\n"
            f"⚠️ إشارة بحثية آلية وفق مواصفات استراتيجية غير مُثبتة الربحية بعد "
            f"(تتطلب Backtest/Walk-Forward قبل التداول الحقيقي)."
        )
    @staticmethod
    def _format_buy_signal(s: dict) -> str:
        """رسالة إشارة محرك Spot Buy المستقل (buy_strategy/)."""
        fm = TelegramNotifier._fmt
        reasons = "\n".join(f"• {r}" for r in (s.get("reasons") or []))
        return (
            f"🟦 SPOT BUY SIGNAL — {s['symbol']}\n"
            f"Strategy: {s.get('display_name') or s.get('strategy_name')}\n"
            f"Market: {str(s.get('market_regime', '')).replace('_', ' ').title()} | TF: {s.get('timeframe', '15m')}\n"
            f"Score: {fm(s.get('score'), '.0f')}/100 | Signal Quality: {s.get('grade')}\n\n"
            f"Entry: {s['entry']:.6f}\n"
            f"Stop Loss: {s['sl']:.6f} (-{fm(s.get('stop_pct'))}%)\n"
            f"TP1 ({s.get('tp1_label', '')}): {s['tp1']:.6f} | {fm(s.get('rr_tp1'), '.1f')}R\n"
            f"TP2 ({s.get('tp2_label', '')}): {s['tp2']:.6f} | {fm(s.get('rr_tp2'), '.1f')}R\n\n"
            f"Position: {fm(s.get('position_usdt'))} USDT (qty {fm(s.get('position_qty'), '.6g')})\n"
            f"Risk: {fm(s.get('risk_usdt'))} USDT\n\n"
            f"Reason:\n{reasons}\n\n"
            f"Invalidation: {s.get('invalidation', '')}\n\n"
            "⚠️ Independent Spot engine (not SMC). Prices and sizes are estimates; strategy not backtested."
        )

    @staticmethod
    def _format_reversal(s: dict) -> str:
        """رسالة إشارة الانعكاس بعد هبوط حاد (HIGH RISK دائمًا)."""
        fm = TelegramNotifier._fmt
        r = s.get("reversal") or {}
        macro = "، ".join(_MACRO_WARNING_AR.get(w, w) for w in (s.get("macro_warnings") or []))
        macro_line = f"⚠️ بيئة السوق العامة معاكسة: {macro}\n" if macro else ""
        htf_line = "" if s.get("htf_trend_ok") else "⚠️ ضد اتجاه 4H: الانعكاس عكس الاتجاه الأكبر.\n"
        tp3_line = f"TP3 (ارتداد 61.8%): {s['tp3']:.6f}\n" if s.get("tp3") else ""
        kl_line = f"{s['key_level_note']}\n" if s.get("key_level_note") else ""
        hist_line = f"{s['historical_low_note']}\n" if s.get("historical_low_note") else ""
        wick_pct = (r.get("wick_ratio") or 0) * 100
        return (
            "🚨 إشارة عالية الخطورة (HIGH RISK) 🚨\n"
            f"🔄 REVERSAL BUY — {s['symbol']}\n"
            "انعكاس محتمل بعد هبوط حاد: شمعة رفض بذيل سفلي طويل وحجم غير معتاد.\n"
            "الدخول بعد تأكيد: إغلاق فوق أعلى شمعة الرفض -- القرار على مسؤوليتك.\n\n"
            f"Entry: {s['entry']:.6f}\n"
            f"Stop Loss: {s['sl']:.6f} (المخاطرة {fm(s.get('risk_pct'))}%)\n"
            f"TP1 (ارتداد 38.2% من الهبوط، حد أدنى 1R، إغلاق {s['tp1_close_pct']:.0f}%): {s['tp1']:.6f}\n"
            f"TP2 (ارتداد 50%، حد أدنى 2R): {s['tp2']:.6f}\n"
            f"{tp3_line}\n"
            f"Blended Net RR (بعد التكاليف): {fm(s.get('net_rr'))}\n\n"
            f"الهبوط: {fm(r.get('drop_atr'), '.1f')} ATR ({fm(r.get('drop_pct'))}%)\n"
            f"الذيل السفلي: {wick_pct:.0f}% من الشمعة ({fm(r.get('wick_atr'))} ATR)\n"
            f"الحجم: {fm(r.get('volume_ratio'))}× المعتاد\n"
            f"{kl_line}{hist_line}{macro_line}{htf_line}"
            f"BTC Regime: {s.get('btc_regime_status')} | Market Breadth: {fm(s.get('breadth_pct'), '.1f')}%\n\n"
            "⚠️ إشارة بحثية آلية غير مُثبتة الربحية (تتطلب Backtest قبل التداول الحقيقي)."
        )
    # ------------------------------------------------------------------
    # 🆕 setup جديد (ترسل إلى قروب المتابعة)
    # ------------------------------------------------------------------
    def send_new_setup(self, symbol: str, setup, sweep: dict | None = None, displacement: dict | None = None) -> bool:
        extra = ""
        if sweep and sweep.get("key_level"):
            from key_levels import describe_key_sweep_ar
            extra += "\n" + describe_key_sweep_ar(sweep)
                    
        if sweep and displacement:
            extra = (
                f"\nSweep: {sweep.get('penetration_atr', 0):.2f} ATR | "
                f"Displacement: {displacement.get('body_atr_ratio', 0):.2f} ATR"
            )
        text = (
            f"🆕 {symbol}: Setup جديد\n"
            f"Entry: {setup.entry_price:.6f} | SL: {setup.sl:.6f}\n"
            f"{setup.zone_type}: {setup.zone_low:.6f} - {setup.zone_high:.6f}"
            f"{extra}\n"
            f"⏳ ينتظر الارتداد (حتى {setup.expires_after_candles} شموع)"
        )
        return self.send_text(self.state_chat_id, text)

    # ------------------------------------------------------------------
    # ❌ إلغاء / ⏰ انتهاء صلاحية (ترسل إلى قروب المتابعة)
    # ------------------------------------------------------------------
    def send_cancel(self, symbol: str, reason_ar: str) -> bool:
        return self.send_text(self.state_chat_id, f"❌ {symbol}: تم الإلغاء\nالسبب: {reason_ar}")

    def send_expire(self, symbol: str, reason_ar: str) -> bool:
        return self.send_text(self.state_chat_id, f"⏰ {symbol}: انتهت الصلاحية\n{reason_ar}")

    def send_secondary_watch(self, symbol: str, reason_ar: str) -> bool:
        return self.send_text(
            self.state_chat_id,
            f"⏳➡️👁️ {symbol}: تم تمديد المراقبة (مراقبة ثانوية)\n{reason_ar}"
        )

    # ------------------------------------------------------------------
    # ⚠️ تحقق الـretracement لكن رُفضت الإشارة (ترسل إلى قروب المتابعة)
    # ------------------------------------------------------------------
    def send_rejected(self, symbol: str, reason_ar: str, details: str = "") -> bool:
        text = f"⚠️ {symbol}: وصل السعر لمنطقة الدخول لكن رُفضت الإشارة\nالسبب: {reason_ar}"
        if details:
            text += f"\n({details})"
        return self.send_text(self.state_chat_id, text)

    # ------------------------------------------------------------------
    # 📊 ملخص دوري (ترسل إلى قروب المتابعة) – سيتم استدعاؤها من main.py
    # ------------------------------------------------------------------
    def send_cycle_summary(self, pending_count: int, cooldown_count: int) -> bool:
        return self.send_text(
            self.state_chat_id,
            f"📊 عدد الصفقات قيد المراقبة: {pending_count} | عدد العملات في كول داون: {cooldown_count}"
        )

    # ------------------------------------------------------------------
    # 📈 تقارير الحالة الجديدة (للإرسال الفوري)
    # ------------------------------------------------------------------
    def send_regime_status(self, regime: dict) -> bool:
        """تقرير حالة سوق البيتكوين (BTC Regime)."""
        trend_ok = regime.get("trend_ok", False)
        vol_ok = regime.get("vol_regime_ok", False)
        shock = regime.get("shock", False)
        reasons = regime.get("trend_fail_reasons", [])
        vol_reason = regime.get("vol_fail_reason", "OK")
        vol_pct = regime.get("vol_percentile")
        vol_pct_str = f"{vol_pct:.1f}" if vol_pct is not None else "N/A"

        text = f"📊 BTC Regime\n"
        trend_icon = "✅" if trend_ok else ("🔄" if regime.get("recovery_mode") else "❌")
        text += f"{trend_icon} Trend: {'OK' if trend_ok else 'FAIL'}"
        if reasons:
            text += f"\n   ❌ أسباب الفشل: {', '.join(reasons)}"
        text += f"\n✅ Volatility: {('OK (منخفض)' if regime.get('vol_low') else 'OK') if vol_ok else 'FAIL'}"
        if not vol_ok and vol_reason != "OK":
            text += f"\n   ❌ السبب: {vol_reason} (pctl={vol_pct_str})"
        else:
            text += f" (pctl={vol_pct_str})"
        text += f"\n✅ Shock: {'❌ YES (ممنوع الدخول)' if shock else '✅ NO (آمن)'}"
        if shock:
            shock_reasons = regime.get("shock_reasons", [])
            if shock_reasons:
                text += f"\n   ⚠️ أسباب الصدمة: {', '.join(shock_reasons)}"
        text += f"\n📌 RSI: {regime.get('rsi', 'N/A')} | Close: {regime.get('close', 'N/A')}"
        return self.send_text(self.state_chat_id, text)

    def send_breadth_status(self, breadth: dict) -> bool:
        """تقرير عرض السوق (Market Breadth)."""
        pct = breadth.get("breadth_pct", 0.0)
        status = breadth.get("status", "UNKNOWN")
        text = (
            f"📊 Market Breadth\n"
            f"📈 النسبة: {pct:.1f}%\n"
            f"📌 الحالة: {status}"
        )
        return self.send_text(self.state_chat_id, text)

    # ------------------------------------------------------------------
    # 🧠 تحديث الحالة المخزنة للرد على الأوامر (يُستدعى من main.py)
    # ------------------------------------------------------------------
    def update_state(self, regime: dict, breadth: dict, pending: int, cooldown: int) -> None:
        """يحتفظ بآخر القيم للرد على الأوامر."""
        self._last_regime = regime
        self._last_breadth = breadth
        self._last_pending = pending
        self._last_cooldown = cooldown

    # ------------------------------------------------------------------
    # 📡 استقبال الأوامر عبر Polling
    # ------------------------------------------------------------------
    def start_polling(self) -> None:
        """تشغيل خيط الاستماع للأوامر في الخلفية."""
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._poll_updates, daemon=True)
        self._thread.start()
        log.info("🔄 بدأ Polling للاستماع لأوامر Telegram")

    def _poll_updates(self) -> None:
        """حلقة لا نهائية لجلب الرسائل الجديدة ومعالجتها."""
        while self._running:
            try:
                resp = requests.get(
                    self.get_updates_url,
                    params={"offset": self._offset, "timeout": 10},
                    timeout=15,
                )
                resp.raise_for_status()
                data = resp.json()
                if data.get("ok"):
                    for update in data.get("result", []):
                        self._offset = update["update_id"] + 1
                        message = update.get("message")
                        if message and message.get("text"):
                            self._handle_command(message["text"], message["chat"]["id"])
            except Exception as e:
                log.error(f"خطأ في Polling: {e}")
            time.sleep(3)

    def _handle_command(self, text: str, chat_id: int) -> None:
        """معالجة الأمر واستدعاء الدالة المناسبة."""
        if text.startswith("/regime"):
            if self._last_regime:
                self.send_text(str(chat_id), self._format_regime_text(self._last_regime))
            else:
                self.send_text(str(chat_id), "⚠️ لا توجد بيانات Regime متاحة حالياً (انتظر دورة مسح كاملة).")
        elif text.startswith("/breadth"):
            if self._last_breadth:
                self.send_text(str(chat_id), self._format_breadth_text(self._last_breadth))
            else:
                self.send_text(str(chat_id), "⚠️ لا توجد بيانات Breadth متاحة حالياً (انتظر دورة مسح كاملة).")
        elif text.startswith("/buystats"):
            if self.buy_stats_fn:
                self.send_text(str(chat_id), self.buy_stats_fn())
            else:
                self.send_text(str(chat_id), "⚠️ محرك Spot Buy غير مفعّل.")
        elif text.startswith("/watch"):
            self._send_list(chat_id, self.watch_fn)
        elif text.startswith("/state") or text.startswith("/stats"):
            self._send_list(chat_id, self.stats_fn)
        elif text.startswith("/open"):
            self._send_list(chat_id, self.open_fn)

    def _send_list(self, chat_id: int, fn) -> None:
        """يرسل قائمة للمحادثات المُعرّفة فقط، مقسّمة حسب حد Telegram."""
        if str(chat_id) not in (str(self.signal_chat_id), str(self.state_chat_id)):
            self.send_text(str(chat_id), f"⛔ هذه المحادثة غير مصرح لها (chat id: {chat_id})")
            return
        if not fn:
            self.send_text(str(chat_id), "⏳ البوت ما زال يبدأ، حاول بعد قليل.")
            return
        try:
            chunk = ""
            for line in fn().split("\n"):
                if len(chunk) + len(line) > 3900:
                    self.send_text(str(chat_id), chunk)
                    chunk = ""
                chunk += line + "\n"
            self.send_text(str(chat_id), chunk)
        except Exception as e:
            log.error(f"فشل تنفيذ أمر القائمة: {e}")
            self.send_text(str(chat_id), "⚠️ تعذر جلب القائمة، حاول لاحقاً.")

    @staticmethod
    def _format_regime_text(regime: dict) -> str:
        """تنسيق تقرير BTC Regime بدون HTML (نص عادي)."""
        trend_ok = regime.get("trend_ok", False)
        vol_ok = regime.get("vol_regime_ok", False)
        shock = regime.get("shock", False)
        reasons = regime.get("trend_fail_reasons", [])
        vol_reason = regime.get("vol_fail_reason", "OK")
        vol_pct = regime.get("vol_percentile")
        vol_pct_str = f"{vol_pct:.1f}" if vol_pct is not None else "N/A"

        text = "📊 BTC Regime\n"
        trend_icon = "✅" if trend_ok else ("🔄" if regime.get("recovery_mode") else "❌")
        text += f"{trend_icon} Trend: {'OK' if trend_ok else 'FAIL'}"
        if reasons:
            text += f"\n   ❌ أسباب الفشل: {', '.join(reasons)}"
        text += f"\n✅ Volatility: {'OK' if vol_ok else 'FAIL'}"
        if not vol_ok and vol_reason != "OK":
            text += f"\n   ❌ السبب: {vol_reason} (pctl={vol_pct_str})"
        else:
            text += f" (pctl={vol_pct_str})"
        text += f"\n✅ Shock: {'❌ YES (ممنوع الدخول)' if shock else '✅ NO (آمن)'}"
        if shock:
            shock_reasons = regime.get("shock_reasons", [])
            if shock_reasons:
                text += f"\n   ⚠️ أسباب الصدمة: {', '.join(shock_reasons)}"
        text += f"\n📌 RSI: {regime.get('rsi', 'N/A')} | Close: {regime.get('close', 'N/A')}"
        if regime.get("recovery_mode"):
            text += f"\n🔄 وضع التعافي: مفعّل (ارتداد Breadth {regime.get('breadth_rebound_pp', 0):.1f} نقطة)"
        return text

    @staticmethod
    def _format_breadth_text(breadth: dict) -> str:
        pct = breadth.get("breadth_pct", 0.0)
        status = breadth.get("status", "UNKNOWN")
        return (
            f"📊 Market Breadth\n"
            f"📈 النسبة: {pct:.1f}%\n"
            f"📌 الحالة: {status}"
        )
