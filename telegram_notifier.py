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
  📈 تقارير الحالة        -> send_regime_status(), send_breadth_status(), ... (جديد)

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

    # ------------------------------------------------------------------
    # 📈 تقارير الحالة الجديدة (ترسل إلى قروب المتابعة)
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

        text = f"📊 <b>BTC Regime</b>\n"
        text += f"✅ Trend: {'OK' if trend_ok else 'FAIL'}"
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
        return self.send_text(self.state_chat_id, text)

    def send_breadth_status(self, breadth: dict) -> bool:
        """تقرير عرض السوق (Market Breadth)."""
        pct = breadth.get("breadth_pct", 0.0)
        status = breadth.get("status", "UNKNOWN")
        text = (
            f"📊 <b>Market Breadth</b>\n"
            f"📈 النسبة: {pct:.1f}%\n"
            f"📌 الحالة: {status}"
        )
        return self.send_text(self.state_chat_id, text)

    def send_asset_quality_status(self, symbol: str, quality: dict) -> bool:
        """تقرير جودة الأصل (Asset Quality)."""
        passed = quality.get("passed", False)
        checks = quality.get("checks", {})
        text = f"📊 <b>{symbol} - Asset Quality</b>\n"
        for key, val in checks.items():
            icon = "✅" if val else "❌"
            text += f"{icon} {key}: {val}\n"
        text += f"📌 النتيجة: {'✅ مقبول' if passed else '❌ مرفوض'}"
        return self.send_text(self.state_chat_id, text)

    def send_htf_status(self, symbol: str, htf: dict) -> bool:
        """تقرير الاتجاه على 4 ساعات (HTF Bias)."""
        trend_ok = htf.get("trend_ok", False)
        rsi_val = htf.get("rsi_value")
        rsi_str = f"{rsi_val:.2f}" if rsi_val is not None else "N/A"
        rsi_sweet = htf.get("rsi_in_sweet_range", False)
        text = (
            f"📊 <b>{symbol} - HTF Bias (4H)</b>\n"
            f"✅ Trend: {'OK' if trend_ok else 'FAIL'}\n"
            f"📈 RSI: {rsi_str} {'(in sweet range)' if rsi_sweet else ''}"
        )
        return self.send_text(self.state_chat_id, text)

    def send_sweep_status(self, symbol: str, sweep: dict | None) -> bool:
        """تقرير Liquidity Sweep."""
        if sweep is None:
            text = f"📊 <b>{symbol} - Liquidity Sweep</b>\n❌ لم يتم العثور على Sweep"
            return self.send_text(self.state_chat_id, text)

        swing_low = sweep.get("swing_low")
        sweep_low = sweep.get("sweep_low")
        penetration = sweep.get("penetration_atr")
        text = (
            f"📊 <b>{symbol} - Liquidity Sweep</b>\n"
            f"✅ Swing Low: {swing_low:.6f}\n"
            f"✅ Sweep Low: {sweep_low:.6f}\n"
            f"✅ Penetration: {penetration:.2f} ATR"
        )
        return self.send_text(self.state_chat_id, text)

    def send_displacement_status(self, symbol: str, displacement: dict | None) -> bool:
        """تقرير Displacement."""
        if displacement is None:
            text = f"📊 <b>{symbol} - Displacement</b>\n❌ لم يتم العثور على Displacement"
            return self.send_text(self.state_chat_id, text)

        body_ratio = displacement.get("body_atr_ratio")
        minor_high = displacement.get("minor_swing_high")
        text = (
            f"📊 <b>{symbol} - Displacement</b>\n"
            f"✅ Body ATR Ratio: {body_ratio:.2f}\n"
            f"✅ Minor Swing High broken: {minor_high:.6f}"
        )
        return self.send_text(self.state_chat_id, text)

    def send_zone_status(self, symbol: str, zone: dict | None) -> bool:
        """تقرير منطقة الدخول (Entry Zone)."""
        if zone is None:
            text = f"📊 <b>{symbol} - Entry Zone</b>\n❌ لم يتم العثور على منطقة دخول صالحة"
            return self.send_text(self.state_chat_id, text)

        zone_type = zone.get("type", "UNKNOWN")
        zone_low = zone.get("zone_low")
        zone_high = zone.get("zone_high")
        fresh = zone.get("fresh", False)
        text = (
            f"📊 <b>{symbol} - Entry Zone</b>\n"
            f"✅ Type: {zone_type}\n"
            f"✅ Range: {zone_low:.6f} - {zone_high:.6f}\n"
            f"✅ Fresh: {'نعم' if fresh else 'لا'}"
        )
        return self.send_text(self.state_chat_id, text)

    def send_confirmation_status(self, symbol: str, confirmation: dict | None) -> bool:
        """تقرير التأكيد النهائي (Confirmation)."""
        if confirmation is None:
            text = f"📊 <b>{symbol} - Confirmation</b>\n⏳ في انتظار التأكيد"
            return self.send_text(self.state_chat_id, text)

        method = confirmation.get("method")
        rejection = confirmation.get("rejection_wick", {})
        micro_mss = confirmation.get("micro_mss", {})
        text = f"📊 <b>{symbol} - Confirmation</b>\n"
        if method:
            text += f"✅ تم التأكيد عبر: {method}\n"
            if method == "rejection_wick":
                text += (
                    f"   Lower Wick Ratio: {rejection.get('lower_wick_ratio', 0):.2f}\n"
                    f"   Close Position: {rejection.get('close_position', 0):.2f}"
                )
            elif method == "micro_mss":
                text += f"   Micro High: {micro_mss.get('micro_high', 'N/A')}"
        else:
            text += "❌ لم يتأكد السعر (لا Rejection Wick ولا Micro MSS)"
        return self.send_text(self.state_chat_id, text)

    def send_economics_status(self, symbol: str, signal: dict) -> bool:
        """تقرير الاقتصاديات (Net RR, EV, Score)."""
        net_rr = signal.get("net_rr", 0.0)
        ev = signal.get("ev", 0.0)
        score = signal.get("score", 0)
        rating = signal.get("rating", "INVALID")
        text = (
            f"📊 <b>{symbol} - Trade Economics</b>\n"
            f"📈 Net RR: {net_rr:.2f}\n"
            f"📈 Expected Value: {ev:.3f}R\n"
            f"🏆 Score: {score} ({rating})"
        )
        return self.send_text(self.state_chat_id, text)
