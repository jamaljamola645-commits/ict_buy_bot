"""
buy_strategy/engine.py
======================
المحرك الرئيسي لـSpot Buy Only. يعمل بالتوازي مع SMC دون أي منطق SMC بداخله.

التدفق في كل دورة:
  1) تصنيف السوق (BTC 4H/1H + اتساع السوق) وتحديد الاستراتيجيات المسموحة.
  2) فحص حدود المخاطرة (إشارات يومية، صفقات مفتوحة، خسارة يومية/أسبوعية).
  3) لكل رمز "مستحق" (ظهرت له شمعة 15M مغلقة جديدة): جودة البيانات -> الاستراتيجيات -> السيولة -> المخاطرة -> التقييم.
  4) أفضل إشارة للرمز: تحقق أخير من السعر الحالي -> إرسال -> تسجيل الحالة والصفقة.

مبادئ الاستمرارية: خطأ رمز واحد لا يوقف الباقي، وخطأ مصدر ثانوي لا يوقف المحرك، ولا تخمين عند نقص البيانات.
الاستثناءات المذكورة في reraise (مثل ExchangeBackoffError) تُمرَّر لأعلى لتتصرف main.py بها.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from datetime import datetime, timezone

import pandas as pd

from . import ta
from .filters import check_data_quality, check_liquidity, liquidity_score, split_symbol, symbol_eligible
from .models import BuySignal, DISPLAY_NAMES, SymbolData, MarketState, UNKNOWN
from .regime_filter import classify_market
from .risk import RiskState, build_trade_plan, check_limits
from .setups import run_setup
from .signal_scoring import compute_score, grade_for
from .signal_state import BuyStateManager, make_signal_id
from .stats import risk_state_from_rows

log = logging.getLogger("ICT-Buy-Bot.buy.engine")

_EXPECTED_BARS = {15: 900, 60: 3600, 240: 14400}


def _now_iso(now: float) -> str:
    return datetime.fromtimestamp(now, tz=timezone.utc).isoformat(timespec="seconds")


def _last_closed_epoch(df, tf_minutes: int) -> int | None:
    if df is None or len(df) == 0:
        return None
    return int(ta._utc_index(df)[-1].timestamp())


def _expected_last_closed_open(now: float, tf_minutes: int) -> int:
    sec = _EXPECTED_BARS[tf_minutes]
    return (int(now) // sec) * sec - sec


# ======================================================================
# مزوّد البيانات: يعيد استخدام كاشات main.py ويقلل طلبات API
# ======================================================================
class ExchangeDataProvider:
    """
    exchange: يوفّر fetch_ohlcv_df(symbol, timeframe, limit=) (كما تستخدمه main.py).
    df15_cache: قاموس main.py (symbol -> df 15m) للقراءة فقط -- لا نكتب فيه كي لا نغيّر سلوك SMC.
    get_4h_fn: دالة (symbol) -> df 4h (مثل get_cached_4h في main.py).
    """

    def __init__(self, exchange, cfg, df15_cache=None, get_4h_fn=None, clock=time.time, btc_symbol="BTC/USDT"):
        self.exchange, self.cfg, self.clock = exchange, cfg, clock
        self.btc_symbol = btc_symbol
        self._btc_1h = None
        self.df15_cache = df15_cache if df15_cache is not None else {}
        self.get_4h_fn = get_4h_fn
        self._own15: dict = {}
        self._own1h: dict = {}
        self._own4h: dict = {}

    def bind_cycle(self, df15_cache: dict, btc_1h=None) -> None:
        """يربط كاش 15M وشموع BTC 1H التي جلبتها main.py هذه الدورة (قراءة فقط) لتجنّب طلبات مكررة."""
        self.df15_cache = df15_cache if df15_cache is not None else {}
        self._btc_1h = btc_1h

    def _fresh(self, df, tf: int, now: float) -> bool:
        closed = ta.closed_only(df, tf, pd.Timestamp(now, unit="s", tz="UTC")) if df is not None else None
        last = _last_closed_epoch(closed, tf)
        return last is not None and last >= _expected_last_closed_open(now, tf)

    def get_15m(self, symbol: str):
        now = self.clock()
        df = self.df15_cache.get(symbol)
        if df is not None and self._fresh(df, 15, now):
            return df
        ent = self._own15.get(symbol)
        if ent and self._fresh(ent[0], 15, now):
            return ent[0]
        if ent and now - ent[1] < self.cfg.H1_REFETCH_MIN_SECONDS:
            return ent[0]
        df = self.exchange.fetch_ohlcv_df(symbol, "15m", limit=self.cfg.FETCH_15M)
        self._own15[symbol] = (df, now)
        return df

    def get_1h(self, symbol: str):
        now = self.clock()
        if symbol == self.btc_symbol and self._btc_1h is not None and self._fresh(self._btc_1h, 60, now):
            return self._btc_1h                       # من دورة SMC الحالية: بلا أي طلب إضافي
        ent = self._own1h.get(symbol)
        if ent and (self._fresh(ent[0], 60, now) or now - ent[1] < self.cfg.H1_REFETCH_MIN_SECONDS):
            return ent[0]
        df = self.exchange.fetch_ohlcv_df(symbol, "1h", limit=self.cfg.FETCH_1H)
        self._own1h[symbol] = (df, now)
        return df

    def get_4h(self, symbol: str):
        if self.get_4h_fn is not None:
            return self.get_4h_fn(symbol)
        now = self.clock()
        ent = self._own4h.get(symbol)
        if ent and now - ent[1] < 900:
            return ent[0]
        df = self.exchange.fetch_ohlcv_df(symbol, "4h", limit=300)
        self._own4h[symbol] = (df, now)
        return df


# ======================================================================
# المحرك
# ======================================================================
class BuyEngine:
    """
    state_mgr : BuyStateManager
    notifier  : يملك send_signal(dict) -> message_id|None (و send_text اختياريًا)
    provider  : get_15m/get_1h/get_4h(symbol) -> DataFrame (قد تحوي الشمعة الجارية؛ يُسقطها المحرك)
    ticker_fn : (symbol) -> قاموس ticker (quoteVolume/bid/ask/last)
    rows_fn   : () -> صفوف active_trades الحديثة لحساب المخاطرة والنتائج (None => لا حدود مبنية على النتائج)
    add_trade_fn(dict) -> bool : تسجيل الصفقة للمتابعة (TP/SL)
    log_event_fn(dict)        : تسجيل قبول/رفض/إلغاء في قاعدة البيانات
    reraise   : tuple استثناءات تُمرَّر لـmain.py (ExchangeBackoffError)
    """

    _RUN_LOCK = threading.Lock()   # يمنع تشغيل دورتين متزامنتين من المحرك نفسه داخل العملية

    def __init__(self, cfg, state_mgr: BuyStateManager, notifier, provider, ticker_fn, rows_fn=None,
                 add_trade_fn=None, log_event_fn=None, reraise: tuple = (), btc_symbol: str = "BTC/USDT",
                 clock=time.time, flow_fn=None):
        self.cfg, self.state, self.notifier, self.provider = cfg, state_mgr, notifier, provider
        self.ticker_fn, self.rows_fn = ticker_fn, rows_fn
        self.add_trade_fn, self.log_event_fn = add_trade_fn, log_event_fn
        self.reraise, self.btc_symbol, self.clock = tuple(reraise), btc_symbol, clock
        self.flow_fn = flow_fn        # (symbol, timeframe) -> {"delta_ratio":..} | None ؛ تأكيد اختياري لا يكون شرط دخول
        self.market: MarketState = MarketState(regime=UNKNOWN)
        self._btc_1h = None
        self._error_until: dict = {}

    # ------------------------------------------------------------------
    def run_cycle(self, universe, smc_regime=None, breadth=None) -> dict:
        if not self.cfg.ENABLED:
            return {"skipped": "disabled"}
        if not BuyEngine._RUN_LOCK.acquire(blocking=False):
            log.warning("المحرك الجديد يعمل حاليًا -- تم تخطي دورة متزامنة.")
            return {"skipped": "already_running"}
        try:
            return self._run(list(universe), smc_regime, breadth)
        finally:
            BuyEngine._RUN_LOCK.release()

    # ------------------------------------------------------------------
    def _log_event(self, **ev) -> None:
        if self.log_event_fn is None:
            return
        try:
            self.log_event_fn(ev)
        except Exception as e:   # noqa: BLE001
            log.warning(f"تعذّر تسجيل حدث المحرك الجديد: {e}")

    def _risk_state(self, now: float) -> RiskState:
        rows = []
        if self.rows_fn is not None:
            try:
                rows = self.rows_fn() or []
            except Exception as e:   # noqa: BLE001
                log.warning(f"تعذّر قراءة صفقات المحرك الجديد لحساب المخاطرة: {e}")
        return risk_state_from_rows(rows, self.cfg, now, self.state.signals_today())

    def _update_market(self, smc_regime, breadth, now: float) -> bool:
        nts = pd.Timestamp(now, unit="s", tz="UTC")
        btc_1h = ta.closed_only(self.provider.get_1h(self.btc_symbol), 60, nts)
        btc_4h = ta.closed_only(self.provider.get_4h(self.btc_symbol), 240, nts)
        self._btc_1h = btc_1h
        self.market = classify_market(btc_1h, btc_4h, breadth, smc_regime, self.cfg, _now_iso(now))
        prev = self.state.last_regime()
        self.state.set_market(self.market.regime, self.market.reasons)
        if prev != self.market.regime:
            log.info(f"🧭 [BuyEngine] حالة السوق: {prev} -> {self.market.regime} ({self.market.reasons}) "
                     f"| المسموح: {list(self.market.allowed)}")
        return True

    def _run(self, universe, smc_regime, breadth) -> dict:
        now = self.clock()
        summary = {"regime": UNKNOWN, "evaluated": 0, "signals": 0, "rejections": Counter(), "errors": 0}
        try:
            self._update_market(smc_regime, breadth, now)
        except self.reraise:
            raise
        except Exception as e:   # noqa: BLE001
            log.warning(f"[BuyEngine] تعذّر تحديث حالة السوق: {e}")
            self.market = MarketState(regime=UNKNOWN, reasons=[f"market_update_failed:{type(e).__name__}"])
            summary["errors"] += 1
        summary["regime"] = self.market.regime
        if not self.market.allowed:
            summary["skipped"] = f"no_strategies_allowed_in_{self.market.regime}"
            self.state.commit()
            return summary

        rs = self._risk_state(now)
        blocked = check_limits(rs, self.cfg)
        if blocked:
            summary["skipped"] = blocked
            log.info(f"[BuyEngine] متوقف هذه الدورة: {blocked}")
            self.state.commit()
            return summary

        bases = {split_symbol(s)[0] for s in universe}
        exp15 = _expected_last_closed_open(now, 15)
        due = []
        for sym in universe:
            ok, _why = symbol_eligible(sym, bases, self.cfg)
            if not ok:
                continue
            if self.state.last_eval(sym) >= exp15:
                continue
            if self._error_until.get(sym, 0) > now:
                continue
            due.append(sym)
        due.sort(key=self.state.last_eval)           # الأقدم فحصًا أولًا (تدوير عادل)
        for sym in due[: self.cfg.MAX_SYMBOLS_PER_CYCLE]:
            limit = check_limits(rs, self.cfg)
            if limit:
                summary["skipped"] = limit
                break
            try:
                out = self._evaluate_symbol(sym, rs, now, summary["rejections"])
                summary["evaluated"] += 1
                if out == "SENT":
                    summary["signals"] += 1
            except self.reraise:
                self.state.commit()
                raise
            except Exception as e:   # noqa: BLE001
                summary["errors"] += 1
                self._error_until[sym] = now + self.cfg.ERROR_BACKOFF_SECONDS
                log.warning(f"[BuyEngine] {sym}: خطأ أثناء الفحص ({type(e).__name__}: {e})")
        self.state.commit()
        if summary["evaluated"]:
            log.info(f"[BuyEngine] {summary['regime']} | فُحص {summary['evaluated']} | إشارات {summary['signals']} | "
                     f"رفض: {dict(summary['rejections'].most_common(5))}")
        return summary

    # ------------------------------------------------------------------
    def _evaluate_symbol(self, symbol: str, rs: RiskState, now: float, rejections: Counter) -> str:
        cfg, market = self.cfg, self.market
        nts = pd.Timestamp(now, unit="s", tz="UTC")
        df15 = ta.closed_only(self.provider.get_15m(symbol), 15, nts)
        df1h = ta.closed_only(self.provider.get_1h(symbol), 60, nts)
        df4h = ta.closed_only(self.provider.get_4h(symbol), 240, nts)

        candle_epoch = _last_closed_epoch(df15, 15)
        if candle_epoch is None:
            rejections["no_15m_data"] += 1
            return "NO_DATA"
        if candle_epoch <= self.state.last_eval(symbol):
            return "ALREADY_EVALUATED"                         # نفس الشمعة: لا إعادة تقييم ولا إشارة مكررة

        ok, why = check_data_quality(df15, df1h, df4h, cfg)
        if not ok:
            rejections[why.split(":")[0]] += 1
            log.debug(f"[BuyEngine] {symbol}: {why}")
            self.state.set_last_eval(symbol, candle_epoch)
            return "BAD_DATA"

        data = SymbolData(symbol=symbol, df15=df15, df1h=df1h, df4h=df4h, btc_1h=self._btc_1h)
        candidates = []
        for strat in market.allowed:
            if self.state.in_cooldown(symbol, strat):
                rejections["cooldown"] += 1
                continue
            res = run_setup(strat, data, market, cfg)
            if not res.passed:
                rejections[f"{strat}:{res.reason.split(':')[0]}"] += 1
                continue
            sid = make_signal_id(symbol, strat, res.candle_ts)
            if self.state.is_duplicate(sid):
                rejections["duplicate_signal"] += 1
                continue
            candidates.append((sid, res))
        if not candidates:
            self.state.set_last_eval(symbol, candle_epoch)
            return "NO_SETUP"

        # ---- بعد اجتياز الشروط الإلزامية فقط: السيولة (طلب API واحد للرمز) ----
        try:
            ticker = self.ticker_fn(symbol)
        except self.reraise:
            raise
        except Exception as e:   # noqa: BLE001
            log.warning(f"[BuyEngine] {symbol}: تعذّر جلب ticker ({e})")
            ticker = None
        liq_ok, liq_why, info = check_liquidity(ticker, cfg)
        if not liq_ok:
            for sid, res in candidates:
                rejections[f"liquidity:{liq_why.split(':')[0]}"] += 1
                self._log_event(signal_id=sid, symbol=symbol, strategy_name=res.strategy, setup_type=res.strategy,
                                market_regime=market.regime, outcome="REJECTED", reason=liq_why)
            self.state.set_last_eval(symbol, candle_epoch)
            return "ILLIQUID"

        # ---- تدفق Taker Buy/Sell الحقيقي لشمعة 15M (Spot) كتأكيد إضافي فقط: غيابه لا يرفض ولا يقبل شيئًا ----
        flow = None
        if self.flow_fn is not None:
            try:
                flow = self.flow_fn(symbol, "15m")
            except self.reraise:
                raise
            except Exception as e:   # noqa: BLE001
                log.debug(f"[BuyEngine] {symbol}: تعذّر جلب تدفق Taker ({e})")
        delta = flow.get("delta_ratio") if isinstance(flow, dict) else None

        scored = []
        for sid, res in candidates:
            plan, why = build_trade_plan(res, res.atr_1h, res.atr_15m, cfg, rs, df1h=df1h)
            if plan is None:
                rejections[f"risk:{why.split(':')[0]}"] += 1
                self._log_event(signal_id=sid, symbol=symbol, strategy_name=res.strategy, setup_type=res.strategy,
                                market_regime=market.regime, outcome="REJECTED", reason=why,
                                raw={"metrics": res.metrics, "entry": res.entry, "invalidation": res.invalidation})
                continue
            comps = dict(res.components)
            comps["liquidity"] = liquidity_score(info, cfg)
            if ta.finite(delta):
                comps["volume"] = 0.85 * comps.get("volume", 0.0) + 0.15 * max(0.0, min(1.0, float(delta) / 0.4))
                res.metrics["taker_delta_ratio"] = float(delta)
            score, detail = compute_score(res.strategy, comps, cfg)
            grade = grade_for(score, cfg)
            if grade is None:
                rejections[f"score_below_min"] += 1
                self._log_event(signal_id=sid, symbol=symbol, strategy_name=res.strategy, setup_type=res.strategy,
                                market_regime=market.regime, outcome="REJECTED", reason=f"score_below_min:{score}",
                                score=score, raw={"components": detail, "metrics": res.metrics})
                continue
            scored.append((score, plan["rr_tp2"], sid, res, plan, grade, detail))
        if not scored:
            self.state.set_last_eval(symbol, candle_epoch)
            return "REJECTED"

        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        score, _rr, sid, res, plan, grade, detail = scored[0]
        for other in scored[1:]:
            rejections["outranked_same_symbol"] += 1
            self._log_event(signal_id=other[2], symbol=symbol, strategy_name=other[3].strategy,
                            setup_type=other[3].strategy, market_regime=market.regime, outcome="REJECTED",
                            reason="outranked_same_symbol", score=other[0])

        # ---- إلغاء الإشارة إن تغيّرت الظروف قبل الإرسال (السعر الحالي) ----
        last = info.get("last")
        if last is not None:
            if last <= plan["stop"]:
                return self._cancel(sid, symbol, res, "price_below_stop_before_send", rejections, candle_epoch)
            if last > res.entry + cfg.MAX_ENTRY_DRIFT_ATR15 * res.atr_15m:
                return self._cancel(sid, symbol, res, "price_drifted_above_entry", rejections, candle_epoch)

        sig = BuySignal(
            signal_id=sid, symbol=symbol, strategy_name=res.strategy, setup_type=res.strategy,
            market_regime=market.regime, timeframe="15m", entry_price=res.entry, stop_loss=plan["stop"],
            take_profit_1=plan["tp1"], take_profit_2=plan["tp2"], rr_tp1=plan["rr_tp1"], rr_tp2=plan["rr_tp2"],
            stop_pct=plan["stop_pct"], score=score, grade=grade, created_at=_now_iso(now), candle_ts=res.candle_ts,
            risk_usdt=plan["risk_usdt"], position_qty=plan["qty"], position_usdt=plan["notional"],
            reasons=res.reasons, invalidation=res.invalidation_text, components=detail,
            tp1_label=plan["tp1_label"], tp2_label=plan["tp2_label"], breadth_pct=market.breadth_pct,
            btc_regime_status=market.regime,
        )
        payload = sig.to_dict()
        payload["display_name"] = DISPLAY_NAMES.get(res.strategy, res.strategy)
        payload["metrics"] = res.metrics

        msg_id = self.notifier.send_signal(payload)
        if msg_id is None:
            # لم تصل الرسالة: لا نعلّم الشمعة كمفحوصة ولا الإشارة كمرسلة (ستُعاد المحاولة، وتلغيها فحوص السعر إن تقادمت)
            rejections["telegram_send_failed"] += 1
            return "SEND_FAILED"

        self.state.mark_sent(sid, symbol, res.strategy)
        self.state.set_last_eval(symbol, candle_epoch)
        rs.signals_today += 1
        rs.open_trades += 1
        rs.open_notional_usdt += plan["notional"]
        self._log_event(signal_id=sid, symbol=symbol, strategy_name=res.strategy, setup_type=res.strategy,
                        market_regime=market.regime, outcome="SENT", reason=None, score=score, grade=grade,
                        entry=sig.entry_price, sl=sig.stop_loss, tp1=sig.take_profit_1, tp2=sig.take_profit_2,
                        rr=sig.rr_tp2, raw=payload)
        if self.add_trade_fn is not None:
            saved = False
            try:
                saved = bool(self.add_trade_fn({
                    "symbol": symbol, "entry": sig.entry_price, "sl": sig.stop_loss,
                    "tp1": sig.take_profit_1, "tp2": sig.take_profit_2, "tp3": None,
                    "message_id": msg_id, "start_candle_ts": res.candle_ts, "entry_is_limit": False,
                    "source": "BUY_ENGINE", "strategy_name": res.strategy, "setup_type": res.strategy,
                    "market_regime": market.regime, "score": score, "risk_usdt": sig.risk_usdt,
                    "position_usdt": sig.position_usdt, "signal_id": sid,
                }))
            except Exception as e:   # noqa: BLE001
                log.warning(f"[BuyEngine] {symbol}: فشل حفظ الصفقة ({e})")
            if not saved and hasattr(self.notifier, "send_text"):
                try:
                    self.notifier.send_text(getattr(self.notifier, "state_chat_id", None),
                                            f"⚠️ {symbol}: لم تُحفظ صفقة المحرك الجديد -- لن تصل تنبيهات TP/SL.")
                except Exception:   # noqa: BLE001
                    pass
        log.info(f"[BuyEngine] ✅ {symbol} {res.strategy} score={score} ({grade}) rr={sig.rr_tp2:.2f}")
        return "SENT"

    def _cancel(self, sid, symbol, res, reason, rejections, candle_epoch) -> str:
        self.state.mark_cancelled(sid)
        self.state.set_last_eval(symbol, candle_epoch)
        rejections[reason] += 1
        self._log_event(signal_id=sid, symbol=symbol, strategy_name=res.strategy, setup_type=res.strategy,
                        market_regime=self.market.regime, outcome="CANCELLED", reason=reason)
        log.info(f"[BuyEngine] {symbol} {res.strategy}: أُلغيت الإشارة قبل الإرسال ({reason})")
        return "CANCELLED"
