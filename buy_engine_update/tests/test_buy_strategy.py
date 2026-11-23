import copy
import json
import sys
import unittest
from unittest import mock

import numpy as np
import pandas as pd

from tests import scenarios as S
from buy_strategy import ta, setups, stats
from buy_strategy import engine as eng_mod
from buy_strategy.engine import BuyEngine, ExchangeDataProvider
from buy_strategy.filters import check_liquidity, is_leveraged_token, liquidity_score, symbol_eligible, check_data_quality
from buy_strategy.models import *   # noqa
from buy_strategy.regime_filter import classify_market
from buy_strategy.risk import RiskState, build_trade_plan, check_limits, pick_targets
from buy_strategy.signal_scoring import compute_score, grade_for
from buy_strategy.signal_state import BuyStateManager, make_signal_id

CFG = S.BuyConfig


def cfg_with(**kw):
    c = type("C", (CFG,), {})
    for k, v in kw.items():
        setattr(c, k, v)
    return c


# ----------------------------------------------------------------------
class TestTA(unittest.TestCase):
    def test_closed_only_drops_forming_candle(self):
        df = S.frame([(1, 2, 0.5, 1.5, 10)] * 5, S.END_15M, 15)
        out = ta.closed_only(df, 15, S.NOW)                       # 13:50 -> آخر مغلقة 13:30
        self.assertEqual(len(out), 5)
        out2 = ta.closed_only(df, 15, pd.Timestamp("2026-11-19 13:40", tz="UTC"))   # 13:30 ما زالت تتكوّن
        self.assertEqual(len(out2), 4)

    def test_closed_only_naive_index(self):
        df = S.frame([(1, 2, 0.5, 1.5, 10)] * 3, S.END_15M, 15)
        df.index = df.index.tz_localize(None)
        self.assertEqual(len(ta.closed_only(df, 15, S.NOW)), 3)

    def test_validate_ohlcv(self):
        good = S.btc_flat(150)
        self.assertEqual(ta.validate_ohlcv(good, 100, 60), (True, "ok"))
        self.assertIn("insufficient", ta.validate_ohlcv(good, 500, 60)[1])
        bad = good.copy(); bad.iloc[-3, bad.columns.get_loc("close")] = np.nan
        self.assertIn("invalid_values", ta.validate_ohlcv(bad, 100, 60)[1])
        inc = good.copy(); inc.iloc[-2, inc.columns.get_loc("high")] = inc.iloc[-2]["low"] - 1
        self.assertIn("invalid_values", ta.validate_ohlcv(inc, 100, 60)[1])
        gap = good.drop(good.index[-20:-10])
        self.assertEqual(ta.validate_ohlcv(gap, 100, 60)[1], "gap_in_recent_candles")
        self.assertEqual(ta.validate_ohlcv(None, 10)[1], "no_data")
        self.assertIn("missing_columns", ta.validate_ohlcv(good.drop(columns=["volume"]), 10)[1])

    def test_shared_indicators_are_reused_not_duplicated(self):
        import indicators
        self.assertIs(ta.ema, indicators.ema)
        self.assertIs(ta.atr, indicators.atr)
        self.assertIs(ta.rsi, indicators.rsi)
        self.assertIs(ta.rolling_percentile, indicators.rolling_percentile)
        # سلسلة ثابتة: percentile = 0 (لا تُصنَّف تقلبًا عاليًا بالخطأ)
        self.assertEqual(ta.rolling_percentile(pd.Series([1.0] * 50), 50), 0.0)

    def test_swings_delegate_to_indicators_definition(self):
        import indicators
        df = S.btc_flat(120)
        self.assertEqual(ta.swing_lows(df, 2, 2), indicators.find_swing_lows(df, lookback=len(df), left=2, right=2))
        self.assertEqual(ta.swing_highs(df, 3, 3), indicators.find_swing_highs(df, lookback=len(df), left=3, right=3))

    def test_excluded_bases_include_smc_list(self):
        from config import Config
        self.assertTrue(set(Config.EXCLUDED_BASE_ASSETS) <= set(CFG.EXCLUDED_BASES))
        self.assertEqual(CFG.MIN_QUOTE_VOLUME_24H, Config.MIN_QUOTE_VOLUME_24H)

    def test_swing_lows_have_no_lookahead(self):
        df = S.frame([(10, 11, 9 + (i == 5) * -3, 10, 1) for i in range(12)], S.END_15M, 15)
        self.assertEqual(ta.swing_lows(df, 2, 2), [5])
        # pivot على آخر شمعة لا يُعتمد (يحتاج right شموع بعده)
        df2 = df.copy(); df2.iloc[-1, df2.columns.get_loc("low")] = 0.1
        self.assertNotIn(len(df2) - 1, ta.swing_lows(df2, 2, 2))

    def test_atr_rsi_basic(self):
        df = S.btc_flat(100)
        self.assertTrue(ta.last_value(ta.atr(df, 14)) > 0)
        up = pd.Series(np.arange(1, 60, dtype=float))
        self.assertEqual(round(ta.last_value(ta.rsi(up, 14))), 100)

    def test_relative_strength(self):
        coin = S.frame([(1, 1, 1, 100 + i, 1) for i in range(30)], S.END_1H, 60)
        btc = S.frame([(1, 1, 1, 100.0, 1) for _ in range(30)], S.END_1H, 60)
        rs = ta.relative_strength(coin, btc)
        self.assertGreater(rs["rs_24h"], 0)
        self.assertIsNone(ta.relative_strength(coin.iloc[:3], btc.iloc[:3])["rs_24h"])


# ----------------------------------------------------------------------
class TestRegime(unittest.TestCase):
    def classify(self, kind, breadth=50.0, smc=None):
        h1, h4 = S.btc_frames(kind)
        return classify_market(h1, h4, {"breadth_pct": breadth}, smc or {}, CFG)

    def test_all_regimes(self):
        self.assertEqual(self.classify("bull").regime, BULLISH)
        self.assertEqual(self.classify("bear").regime, BEARISH)
        self.assertEqual(self.classify("crash").regime, CRASH)
        self.assertEqual(self.classify("recovery").regime, RECOVERY)
        self.assertEqual(self.classify("range").regime, RANGE)

    def test_unknown_on_insufficient_or_bad_data(self):
        h1, h4 = S.btc_frames("bull")
        self.assertEqual(classify_market(h1.iloc[-30:], h4, None, {}, CFG).regime, UNKNOWN)
        self.assertEqual(classify_market(None, h4, None, {}, CFG).regime, UNKNOWN)
        bad = h1.copy(); bad.iloc[-1, bad.columns.get_loc("close")] = np.nan
        m = classify_market(bad, h4, None, {}, CFG)
        self.assertEqual(m.regime, UNKNOWN)
        self.assertEqual(m.allowed, ())

    def test_high_volatility(self):
        h1, h4 = S.btc_frames("range")
        h1 = h1.copy()
        # تذبذب واسع في آخر 10 شموع بدون هبوط حاد ولا اتجاه (ATR يقفز)
        for j, i in enumerate(range(len(h1) - 10, len(h1))):
            sgn = 1 if j % 2 == 0 else -1
            base = h1.iloc[i - 1]["close"] if i else h1.iloc[i]["open"]
            c = 60000.0 + sgn * 600.0
            h1.iloc[i, h1.columns.get_loc("open")] = base
            h1.iloc[i, h1.columns.get_loc("close")] = c
            h1.iloc[i, h1.columns.get_loc("high")] = max(base, c) + 150
            h1.iloc[i, h1.columns.get_loc("low")] = min(base, c) - 150
        m = classify_market(h1, h4, {"breadth_pct": 50.0}, {}, CFG)
        self.assertIn(m.regime, (HIGH_VOLATILITY, CRASH, RECOVERY))   # تقلب غير عادي لا يُصنَّف اتجاهًا/عرضيًا
        self.assertNotIn(m.regime, (BULLISH, BEARISH, RANGE))

    def test_smc_shock_flag_is_used_as_extra_evidence(self):
        # بيانات BTC هابطة بلا استقرار + shock من SMC => CRASH
        self.assertEqual(self.classify("bear", smc={"shock": True}).regime, CRASH)
        # shock مع بيانات هادئة ومستقرة لا يكفي وحده لإعلان "انهيار نشط"
        self.assertNotEqual(self.classify("range", smc={"shock": True}).regime, CRASH)

    def test_allowed_strategies_follow_config_and_disable_flags(self):
        c = cfg_with(STRATEGY_ENABLED={**CFG.STRATEGY_ENABLED, "RS_BREAKOUT": False})
        h1, h4 = S.btc_frames("bull")
        m = classify_market(h1, h4, {"breadth_pct": 50.0}, {}, c)
        self.assertNotIn("RS_BREAKOUT", m.allowed)
        self.assertEqual(CFG.ALLOWED_BY_REGIME[UNKNOWN], ())

    def test_uses_smc_vol_percentile_when_available(self):
        h1, h4 = S.btc_frames("range")
        m = classify_market(h1, h4, {"breadth_pct": 50.0}, {"vol_percentile": 99.0}, CFG)
        self.assertEqual(m.regime, HIGH_VOLATILITY)
        self.assertEqual(m.details["vol_percentile_source"], "smc_regime")
        m2 = classify_market(h1, h4, {"breadth_pct": 50.0}, {"vol_percentile": float("nan")}, CFG)
        self.assertEqual(m2.details["vol_percentile_source"], "own_window")
        self.assertEqual(m2.regime, RANGE)

    def test_crash_only_allows_capitulation(self):
        self.assertEqual(self.classify("crash").allowed, (CAPITULATION,))
        self.assertTrue(self.classify("crash").btc_crash_active)


# ----------------------------------------------------------------------
class TestSetups(unittest.TestCase):
    def test_four_setups_pass_on_valid_data(self):
        for fn, d, m in (
            (setups.detect_capitulation, S.capitulation_data(), S.regime(RECOVERY)),
            (setups.detect_relief, S.relief_data(), S.regime(BEARISH)),
            (setups.detect_rs_breakout, S.rs_data(), S.regime(BULLISH)),
            (setups.detect_range_rebound, S.range_data(), S.regime(RANGE)),
        ):
            r = fn(d, m, CFG)
            self.assertTrue(r.passed, f"{fn.__name__}: {r.reason}")
            self.assertGreater(r.entry, r.invalidation)
            self.assertTrue(all(0.0 <= v <= 1.0 for v in r.components.values()))
            self.assertTrue(r.reasons)

    # ---- Capitulation ----
    def test_cap_requires_volume_climax(self):
        d = S.capitulation_data(climax_vol=1200.0)
        d.df1h.iloc[-8:, d.df1h.columns.get_loc("volume")] = 1000.0       # لا ذروة حجم في أي شمعة حديثة
        r = setups.detect_capitulation(d, S.regime(RECOVERY), CFG)
        self.assertEqual((r.passed, r.reason), (False, "no_selling_climax"))

    def test_cap_rejects_lower_low_after_climax(self):
        r = setups.detect_capitulation(S.capitulation_data(lower_low_after=True), S.regime(RECOVERY), CFG)
        self.assertFalse(r.passed)
        self.assertEqual(r.reason, "lower_low_after_climax")

    def test_cap_requires_bullish_confirmation(self):
        d = S.capitulation_data()
        i = d.df15.columns.get_loc("close")
        d.df15.iloc[-1, i] = d.df15.iloc[-1]["open"] - 0.1   # شمعة هابطة
        self.assertEqual(setups.detect_capitulation(d, S.regime(RECOVERY), CFG).reason, "no_bullish_15m_confirmation")

    def test_cap_no_chasing(self):
        r = setups.detect_capitulation(S.capitulation_data(final_close=98.5), S.regime(RECOVERY), CFG)
        self.assertEqual(r.reason, "extended_from_low")

    def test_cap_strict_mode_during_btc_crash(self):
        d = S.capitulation_data()
        r = setups.detect_capitulation(d, S.regime(CRASH, btc_stabilizing=True), CFG)
        self.assertFalse(r.passed)
        self.assertTrue(r.reason.startswith("strict_mode"), r.reason)
        # حتى مع حجم كافٍ: لا دخول إن لم يستقر BTC
        d2 = S.capitulation_data(climax_vol=9000.0)
        r2 = setups.detect_capitulation(d2, S.regime(CRASH, btc_stabilizing=False), CFG)
        self.assertFalse(r2.passed)

    def test_cap_not_at_support(self):
        d = S.capitulation_data()
        d.df4h["low"] = 80.0          # دعم 4H بعيد جدًا تحت القاع
        d.df1h = d.df1h.iloc[-45:]    # تاريخ 1H أقصر من أن يُنتج دعمًا سابقًا موثوقًا
        self.assertEqual(setups.detect_capitulation(d, S.regime(RECOVERY), CFG).reason, "not_at_support")

    # ---- Relief ----
    def test_relief_needs_bearish_market_and_no_btc_crash(self):
        d = S.relief_data()
        self.assertEqual(setups.detect_relief(d, S.regime(BULLISH), CFG).reason, "market_not_bearish")
        m = S.regime(BEARISH); m.btc_crash_active = True
        self.assertEqual(setups.detect_relief(d, m, CFG).reason, "btc_crash_active")

    def test_relief_rejects_weak_volume(self):
        r = setups.detect_relief(S.relief_data(vol_last=500.0), S.regime(BEARISH), CFG)
        self.assertEqual(r.reason, "weak_volume_on_breakout")

    def test_relief_rejects_continuing_decline(self):
        d = S.relief_data()
        i = d.df1h.columns.get_loc("low")
        d.df1h.iloc[-2, i] = 90.0       # قاع أدنى حديث => الهبوط مستمر
        d.df1h.iloc[-2, d.df1h.columns.get_loc("close")] = 95.0
        self.assertEqual(setups.detect_relief(d, S.regime(BEARISH), CFG).reason, "downtrend_still_making_lows")

    # ---- RS breakout ----
    def test_rs_rejects_weak_vs_btc(self):
        r = setups.detect_rs_breakout(S.rs_data(coin_flat=True), S.regime(BULLISH), CFG)
        self.assertEqual(r.reason, "weak_vs_btc")

    def test_rs_rejects_wick_only_breakout(self):
        d = S.rs_data()
        # شمعة الاختراق (146): نجعل الإغلاق تحت المقاومة (اختراق بالذيل فقط)
        i = d.df1h.columns.get_loc("close")
        d.df1h.iloc[-4, i] = 101.9
        r = setups.detect_rs_breakout(d, S.regime(BULLISH), CFG)
        self.assertFalse(r.passed)
        self.assertEqual(r.reason, "no_valid_breakout")

    def test_rs_rejects_low_volume_breakout(self):
        d = S.rs_data()
        d.df1h.iloc[-4, d.df1h.columns.get_loc("volume")] = 900.0
        self.assertEqual(setups.detect_rs_breakout(d, S.regime(BULLISH), CFG).reason, "no_valid_breakout")

    def test_rs_no_chasing_when_extended(self):
        d = S.rs_data()
        for col in ("open", "high", "low", "close"):
            d.df15.iloc[-1, d.df15.columns.get_loc(col)] += 0.0
        d.df15.iloc[-1, d.df15.columns.get_loc("close")] = 104.2
        d.df15.iloc[-1, d.df15.columns.get_loc("high")] = 104.3
        r = setups.detect_rs_breakout(d, S.regime(BULLISH), CFG)
        self.assertIn(r.reason, ("extended_after_retest", "extended_no_retest"))

    def test_rs_blocked_when_btc_crash(self):
        self.assertEqual(setups.detect_rs_breakout(S.rs_data(), S.regime(CRASH), CFG).reason, "btc_crash_active")

    def test_rs_failed_breakout_back_inside(self):
        d = S.rs_data()
        d.df1h.iloc[-2, d.df1h.columns.get_loc("close")] = 101.0
        d.df1h.iloc[-2, d.df1h.columns.get_loc("low")] = 100.8
        self.assertEqual(setups.detect_rs_breakout(d, S.regime(BULLISH), CFG).reason, "breakout_failed_back_inside")

    # ---- Range ----
    def test_range_no_mid_range_entry(self):
        d = S.range_data()
        d.df15.iloc[-1, d.df15.columns.get_loc("close")] = 100.0
        d.df15.iloc[-1, d.df15.columns.get_loc("high")] = 100.1
        self.assertEqual(setups.detect_range_rebound(d, S.regime(RANGE), CFG).reason, "not_in_lower_range")

    def test_range_rejects_confirmed_support_break(self):
        d = S.range_data()
        d.df1h.iloc[-1, d.df1h.columns.get_loc("close")] = 95.5
        d.df1h.iloc[-1, d.df1h.columns.get_loc("low")] = 95.3
        d.df1h.iloc[-1, d.df1h.columns.get_loc("open")] = 96.6
        self.assertEqual(setups.detect_range_rebound(d, S.regime(RANGE), CFG).reason, "support_broken")

    def test_range_rejects_trending_market(self):
        d = S.range_data()
        n = len(d.df1h)
        trend = np.linspace(90, 120, n)
        for col, off in (("open", 0), ("close", 0), ("high", 0.3), ("low", -0.3)):
            d.df1h[col] = trend + off
        self.assertFalse(setups.detect_range_rebound(d, S.regime(RANGE), CFG).passed)

    def test_range_needs_momentum_confirmation(self):
        d = S.range_data()
        d.df15.iloc[-1, d.df15.columns.get_loc("close")] = d.df15.iloc[-1]["open"] - 0.05
        self.assertEqual(setups.detect_range_rebound(d, S.regime(RANGE), CFG).reason, "no_momentum_confirmation")

    def test_run_setup_isolates_exceptions(self):
        d = S.range_data()
        d.df15 = d.df15.drop(columns=["close"])
        r = setups.run_setup(RANGE_REBOUND, d, S.regime(RANGE), CFG)
        self.assertFalse(r.passed)
        self.assertTrue(r.reason.startswith("setup_error"))
        self.assertEqual(setups.run_setup("NOPE", d, S.regime(RANGE), CFG).reason, "unknown_strategy")

    def test_no_look_ahead_forming_candle_ignored(self):
        """نفس النتيجة سواء أُضيفت شمعة جارية (غير مغلقة) في النهاية أم لا بعد closed_only."""
        d = S.range_data()
        base = setups.detect_range_rebound(d, S.regime(RANGE), CFG)
        forming = d.df15.iloc[[-1]].copy()
        forming.index = forming.index + pd.Timedelta(minutes=15)       # open 13:45 => مغلقة 14:00 > 13:50
        forming.iloc[0, forming.columns.get_loc("close")] = 50.0         # قيمة شاذة لو استُخدمت لتغيّر القرار
        df_with = pd.concat([d.df15, forming])
        d2 = SymbolData("T/USDT", ta.closed_only(df_with, 15, S.NOW), d.df1h, d.df4h, d.btc_1h)
        again = setups.detect_range_rebound(d2, S.regime(RANGE), CFG)
        self.assertEqual((base.passed, base.entry), (again.passed, again.entry))


# ----------------------------------------------------------------------
class TestScoringAndFilters(unittest.TestCase):
    def test_weights_sum_100_for_every_strategy(self):
        for st in STRATEGIES:
            self.assertEqual(sum(CFG.SCORE_WEIGHTS[st].values()), 100, st)
        self.assertEqual(set(CFG.SCORE_WEIGHTS), set(STRATEGIES))

    def test_compute_score_and_grades(self):
        full = {k: 1.0 for k in SCORE_COMPONENTS}
        s, detail = compute_score(CAPITULATION, full, CFG)
        self.assertEqual(s, 100.0)
        self.assertEqual(grade_for(100, CFG), "A")
        self.assertEqual(grade_for(75, CFG), "B")
        self.assertIsNone(grade_for(69.9, CFG))
        s0, _ = compute_score(RANGE_REBOUND, {"zone": 5.0, "volume": float("nan")}, CFG)   # قيم شاذة تُقصّ/تُهمل
        self.assertEqual(s0, 25.0)
        with self.assertRaises(KeyError):
            compute_score("X", full, CFG)

    def test_min_score_configurable(self):
        c = cfg_with(MIN_SCORE=90, GRADE_B_MIN=90)
        self.assertIsNone(grade_for(85, c))

    def test_leveraged_and_symbol_eligibility(self):
        bases = {"BTC", "ETH", "JUP", "SOL"}
        self.assertTrue(is_leveraged_token("BTCUP", bases))
        self.assertFalse(is_leveraged_token("JUP", bases))
        self.assertFalse(symbol_eligible("USDC/USDT", bases, CFG)[0])
        self.assertFalse(symbol_eligible("ETHDOWN/USDT", bases, CFG)[0])
        self.assertFalse(symbol_eligible("SOL/BTC", bases, CFG)[0])
        self.assertTrue(symbol_eligible("SOL/USDT", bases, CFG)[0])

    def test_liquidity_filter(self):
        good = {"quoteVolume": 10e6, "bid": 100.0, "ask": 100.05, "last": 100.02}
        self.assertTrue(check_liquidity(good, CFG)[0])
        self.assertEqual(check_liquidity({**good, "quoteVolume": 1e6}, CFG)[1][:13], "low_liquidity")
        self.assertTrue(check_liquidity({**good, "ask": 101.0}, CFG)[1].startswith("high_spread"))
        self.assertEqual(check_liquidity({"quoteVolume": 10e6}, CFG)[1], "spread_unavailable")
        self.assertEqual(check_liquidity({"bid": 1, "ask": 1.0}, CFG)[1], "quote_volume_unavailable")
        self.assertEqual(check_liquidity(None, CFG)[1], "ticker_unavailable")
        # بديل: دفتر أوامر
        self.assertTrue(check_liquidity({"quoteVolume": 10e6}, CFG, {"bids": [[100.0, 1]], "asks": [[100.04, 1]]})[0])
        ok, _, info = check_liquidity(good, CFG)
        self.assertTrue(0 < liquidity_score(info, CFG) <= 1)

    def test_data_quality(self):
        d = S.capitulation_data()
        self.assertTrue(check_data_quality(d.df15, d.df1h, d.df4h, CFG)[0])
        self.assertFalse(check_data_quality(d.df15.iloc[-10:], d.df1h, d.df4h, CFG)[0])
        self.assertFalse(check_data_quality(d.df15, d.df1h, None, CFG)[0])


# ----------------------------------------------------------------------
class TestRisk(unittest.TestCase):
    def res(self, entry=100.0, inv=98.0, targets=None):
        return SetupResult(strategy=CAPITULATION, passed=True, entry=entry, invalidation=inv,
                           targets=targets if targets is not None else [(104.0, "a"), (106.0, "b")])

    def test_plan_values_and_sizing(self):
        plan, why = build_trade_plan(self.res(), 1.0, 0.4, CFG, RiskState())
        self.assertIsNone(why)
        self.assertAlmostEqual(plan["stop"], 98.0 - 0.15)
        risk = 100.0 - plan["stop"]
        self.assertEqual(plan["tp2"], 106.0)           # هدف 104 لا يحقق 2R مع هذا الوقف، فيُختار 106
        self.assertAlmostEqual(plan["rr_tp2"], 6.0 / risk, places=6)
        self.assertGreaterEqual(plan["rr_tp2"], CFG.MIN_RR)
        self.assertGreater(plan["tp2"], plan["tp1"])
        # المخاطرة الفعلية (مع الرسوم والانزلاق) ≈ 0.5% من 500 = 2.5 USDT
        self.assertAlmostEqual(plan["risk_usdt"], 2.5, places=6)
        self.assertLessEqual(plan["notional"], CFG.CAPITAL_USDT * CFG.MAX_POSITION_PCT / 100)

    def test_rr_below_two_rejected(self):
        plan, why = build_trade_plan(self.res(targets=[(103.0, "a")]), 1.0, 0.4, CFG, RiskState())
        self.assertIsNone(plan)
        self.assertTrue(why.startswith("rr_below_min"))

    def test_targets_below_entry_ignored(self):
        plan, why = build_trade_plan(self.res(targets=[(99.0, "x")]), 1.0, 0.4, CFG, RiskState())
        self.assertTrue(why.startswith("rr_below_min"))

    def test_stop_validations(self):
        self.assertEqual(build_trade_plan(self.res(inv=101.0), 1.0, 0.4, CFG, RiskState())[1], "invalid_stop")
        self.assertTrue(build_trade_plan(self.res(inv=99.9), 0.01, 0.4, CFG, RiskState())[1].startswith("stop_too_tight"))
        self.assertTrue(build_trade_plan(self.res(inv=99.6), 0.05, 5.0, CFG, RiskState())[1].startswith("stop_inside_noise"))
        self.assertTrue(build_trade_plan(self.res(inv=90.0, targets=[(130.0, "t")]), 1.0, 0.4, CFG, RiskState())[1]
                        .startswith("stop_too_wide"))
        self.assertEqual(build_trade_plan(self.res(), 0.0, 0.4, CFG, RiskState())[1], "invalid_inputs")

    def test_position_too_small_and_cash_limits(self):
        # وقف واسع جدًا نسبيًا مع رأس مال صغير => قيمة المركز أقل من الحد الأدنى
        small = cfg_with(CAPITAL_USDT=50.0)
        plan, why = build_trade_plan(self.res(inv=95.0, targets=[(115.0, "t")]), 1.0, 0.4, small, RiskState())
        self.assertIsNone(plan)
        self.assertTrue(why.startswith("position_too_small") or why == "insufficient_available_cash", why)
        # لا يتجاوز الرصيد المتاح: صفقات مفتوحة تستهلك المتاح
        busy = RiskState(open_notional_usdt=345.0)
        plan, why = build_trade_plan(self.res(), 1.0, 0.4, CFG, busy)
        self.assertEqual(why, "insufficient_available_cash")

    def test_position_scaled_down_by_cap(self):
        c = cfg_with(MAX_POSITION_PCT=5.0)     # سقف 25 USDT
        plan, _ = build_trade_plan(self.res(), 1.0, 0.4, c, RiskState())
        self.assertAlmostEqual(plan["notional"], 25.0)
        self.assertLess(plan["risk_usdt"], 2.5)

    def test_check_limits(self):
        self.assertIsNone(check_limits(RiskState(), CFG))
        self.assertEqual(check_limits(RiskState(signals_today=3), CFG), "daily_signal_cap_reached")
        self.assertEqual(check_limits(RiskState(open_trades=2), CFG), "max_open_trades_reached")
        self.assertEqual(check_limits(RiskState(loss_today_usdt=5.0), CFG), "daily_loss_limit_reached")
        self.assertEqual(check_limits(RiskState(loss_week_usdt=12.5), CFG), "weekly_loss_limit_reached")
        self.assertIsNone(check_limits(RiskState(loss_today_usdt=4.99, signals_today=2, open_trades=1), CFG))

    def test_pick_targets_fallback_tp1(self):
        tp1, l1, tp2, l2, why = pick_targets(100.0, 2.0, [(105.0, "far")], CFG)
        self.assertEqual((tp1, l1, tp2, why), (102.0, "1R", 105.0, ""))


# ----------------------------------------------------------------------
class FakeStore:
    def __init__(self):
        self.data = {"pending_setups": {}, "sent_signals": {}}
        self.saves = 0

    def save(self):
        self.saves += 1


class TestState(unittest.TestCase):
    def test_signal_id_components(self):
        sid = make_signal_id("A/USDT", CAPITULATION, "2026-11-19 13:30:00+00:00")
        for part in ("A/USDT", CAPITULATION, "LONG", "15m", "13:30"):
            self.assertIn(part, sid)

    def test_dedup_cooldown_daily_and_isolation_from_smc(self):
        t = [1_000_000.0]
        store = FakeStore()
        m = BuyStateManager(store, CFG, clock=lambda: t[0])
        self.assertFalse(m.is_duplicate("x"))
        m.mark_sent("x", "A/USDT", CAPITULATION)
        self.assertTrue(m.is_duplicate("x"))
        self.assertTrue(m.in_cooldown("A/USDT", CAPITULATION))
        self.assertFalse(m.in_cooldown("A/USDT", RS_BREAKOUT))      # لكل استراتيجية
        self.assertFalse(m.in_cooldown("B/USDT", CAPITULATION))     # ولكل عملة
        self.assertEqual(m.signals_today(), 1)
        m.mark_cancelled("y")
        self.assertTrue(m.is_duplicate("y"))                         # الملغاة لا تُعاد كجديدة
        t[0] += CFG.COOLDOWN_MINUTES[CAPITULATION] * 60 + 1
        self.assertFalse(m.in_cooldown("A/USDT", CAPITULATION))
        t[0] += 86400 * 1.1
        self.assertEqual(m.signals_today(), 0)                       # يوم UTC جديد
        # لا تأثير على مفاتيح SMC
        self.assertEqual(store.data["pending_setups"], {})
        self.assertEqual(store.data["sent_signals"], {})
        self.assertIn("buy_engine", store.data)

    def test_prune_and_persistence_roundtrip(self):
        t = [2_000_000.0]
        store = FakeStore()
        m = BuyStateManager(store, CFG, clock=lambda: t[0])
        m.mark_sent("old", "A/USDT", CAPITULATION)
        m.set_last_eval("A/USDT", 123)
        m.commit()
        self.assertEqual(store.saves, 1)
        reloaded = FakeStore()
        reloaded.data = json.loads(json.dumps(store.data))          # كما يحدث عبر JSONB بعد إعادة التشغيل
        m2 = BuyStateManager(reloaded, CFG, clock=lambda: t[0])
        self.assertTrue(m2.is_duplicate("old"))
        self.assertEqual(m2.last_eval("A/USDT"), 123)
        t[0] += CFG.SIGNAL_ID_TTL_HOURS * 3600 + 10
        m2.prune()
        self.assertFalse(m2.is_duplicate("old"))


# ----------------------------------------------------------------------
class TestStats(unittest.TestCase):
    def row(self, **kw):
        base = dict(source="BUY_ENGINE", status="CLOSED", closed_reason="SL", entry=100.0, sl=98.0, tp1=102.0, tp2=104.0,
                    tp1_hit=False, strategy_name="A", market_regime="RANGE", symbol="X/USDT", position_usdt=100.0,
                    closed_at=pd.Timestamp.now(tz="UTC"), id=1)
        base.update(kw)
        return base

    def test_outcomes(self):
        sl = stats.trade_outcome(self.row(), CFG)
        self.assertAlmostEqual(sl["pnl_percent_gross"], -2.0)
        self.assertAlmostEqual(sl["pnl_percent"], -2.3)
        be = stats.trade_outcome(self.row(closed_reason="BE", tp1_hit=True), CFG)
        self.assertAlmostEqual(be["pnl_percent_gross"], 1.0)
        win = stats.trade_outcome(self.row(closed_reason="ALL_TARGETS", tp1_hit=True, tp2_hit=True), CFG)
        self.assertAlmostEqual(win["pnl_percent_gross"], 3.0)
        self.assertEqual(stats.trade_outcome(self.row(closed_reason="MISSED"), CFG)["state"], "NOT_EXECUTED")
        self.assertEqual(stats.trade_outcome(self.row(status="OPEN", closed_reason=None), CFG)["state"], "OPEN")

    def test_performance_per_strategy_excludes_smc_and_unexecuted(self):
        rows = [
            self.row(id=1, strategy_name="A", closed_reason="ALL_TARGETS", tp1_hit=True),
            self.row(id=2, strategy_name="A"),
            self.row(id=3, strategy_name="B", closed_reason="ALL_TARGETS", tp1_hit=True),
            self.row(id=4, strategy_name="B", closed_reason="MISSED"),
            self.row(id=5, source="SMC", strategy_name="A"),
            self.row(id=6, strategy_name="B", status="OPEN", closed_reason=None),
        ]
        per = stats.performance(rows, CFG, "strategy_name")
        self.assertEqual(per["A"]["closed"], 2)
        self.assertEqual((per["A"]["wins"], per["A"]["losses"]), (1, 1))
        self.assertAlmostEqual(per["A"]["win_rate"], 50.0)
        self.assertEqual(per["B"]["closed"], 1)
        self.assertEqual(per["B"]["open"], 1)
        self.assertIsNone(per["B"]["profit_factor"])                 # لا خسائر
        self.assertIsNone(stats.performance(rows, CFG, "strategy_name").get("SMC"))
        self.assertIn("RANGE", stats.performance(rows, CFG, "market_regime"))
        self.assertIn("X/USDT", stats.performance(rows, CFG, "symbol"))
        self.assertIn("A", stats.format_report(rows, CFG))

    def test_drawdown_and_profit_factor(self):
        rows = [self.row(id=i, closed_at=pd.Timestamp("2026-11-01", tz="UTC") + pd.Timedelta(hours=i),
                         closed_reason=r, tp1_hit=(r != "SL"))
                for i, r in enumerate(["ALL_TARGETS", "SL", "SL", "ALL_TARGETS"], 1)]
        s = stats.performance(rows, CFG)["ALL"]
        self.assertGreater(s["max_drawdown_pct"], 4.0)
        self.assertGreater(s["profit_factor"], 0)

    def test_risk_state_from_rows(self):
        now = pd.Timestamp.now(tz="UTC")
        rows = [
            self.row(id=1, status="OPEN", closed_reason=None, position_usdt=80.0),
            self.row(id=2, closed_at=now - pd.Timedelta(hours=2)),                # خسارة اليوم
            self.row(id=3, closed_at=now - pd.Timedelta(days=3)),                 # خسارة هذا الأسبوع فقط
            self.row(id=4, closed_at=now - pd.Timedelta(days=9)),                 # أقدم من أسبوع
            self.row(id=5, source="SMC", closed_at=now - pd.Timedelta(hours=1)),  # SMC لا يُحتسب
        ]
        rs = stats.risk_state_from_rows(rows, CFG, now.timestamp(), 1)
        self.assertEqual((rs.open_trades, rs.open_notional_usdt, rs.signals_today), (1, 80.0, 1))
        self.assertAlmostEqual(rs.loss_today_usdt, 2.3, places=6)
        self.assertAlmostEqual(rs.loss_week_usdt, 4.6, places=6)


# ----------------------------------------------------------------------
class FakeNotifier:
    def __init__(self, ok=True):
        self.sent, self.ok, self.texts = [], ok, []
        self.state_chat_id = "1"

    def send_signal(self, sig):
        self.sent.append(sig)
        return 777 if self.ok else None

    def send_text(self, chat, text):
        self.texts.append(text)


class FakeProvider:
    def __init__(self, data_by_symbol, btc=None):
        self.d, self.calls = data_by_symbol, 0
        self.btc = btc if btc is not None else S.btc_flat()

    def get_15m(self, s):
        self.calls += 1
        if isinstance(self.d[s], Exception):
            raise self.d[s]
        return self.d[s].df15

    def get_1h(self, s):
        return self.btc if s == "BTC/USDT" else self.d[s].df1h

    def get_4h(self, s):
        return S.df4h_flat(60000.0) if s == "BTC/USDT" else self.d[s].df4h


class Boom(Exception):
    pass


NOW = S.NOW.timestamp()
GOOD_TICKER = {"quoteVolume": 10e6, "bid": 97.49, "ask": 97.51, "last": 97.5}


def make_engine(symbols, regime_state=None, ticker=None, notifier=None, rows=None, trade_ok=True, cfg=CFG, store=None,
                clock=None):
    events, trades = [], []
    store = store or FakeStore()
    clk = clock or (lambda: NOW)
    state = BuyStateManager(store, cfg, clock=clk)
    notifier = notifier or FakeNotifier()
    provider = FakeProvider(symbols)
    e = BuyEngine(
        cfg, state, notifier, provider,
        ticker_fn=(lambda s: (ticker if ticker is not None else GOOD_TICKER)),
        rows_fn=(lambda: rows or []),
        add_trade_fn=lambda t: (trades.append(t) or trade_ok),
        log_event_fn=events.append, reraise=(Boom,), clock=clk,
    )
    patcher = mock.patch.object(eng_mod, "classify_market",
                                lambda *a, **k: regime_state or S.regime(RANGE))
    patcher.start()
    e._patcher = patcher
    e.events, e.trades, e.store = events, trades, store
    return e


class TestEngine(unittest.TestCase):
    def tearDown(self):
        mock.patch.stopall()

    def universe(self):
        return ["BTC/USDT", "AAA/USDT", "USDC/USDT"]

    def test_full_flow_sends_one_buy_signal_and_registers_trade(self):
        e = make_engine({"AAA/USDT": S.range_data(), "BTC/USDT": S.range_data()})
        out = e.run_cycle(["AAA/USDT"], {}, {"breadth_pct": 50})
        self.assertEqual(out["signals"], 1, out)
        sig = e.notifier.sent[0]
        self.assertEqual((sig["source"], sig["direction"], sig["strategy_name"]), ("BUY_ENGINE", "LONG", RANGE_REBOUND))
        self.assertTrue(sig["is_buy_engine"])
        self.assertGreater(sig["tp2"], sig["tp1"])
        self.assertGreater(sig["entry"], sig["sl"])
        self.assertGreaterEqual(sig["rr_tp2"], 2.0)
        self.assertIn(sig["grade"], ("A", "B"))
        self.assertGreaterEqual(sig["score"], CFG.MIN_SCORE)
        self.assertEqual(e.trades[0]["source"], "BUY_ENGINE")
        self.assertFalse(e.trades[0]["entry_is_limit"])
        self.assertTrue(any(ev["outcome"] == "SENT" for ev in e.events))
        self.assertIn("buy_engine", e.store.data)
        self.assertEqual(e.store.data["pending_setups"], {})          # لا لمس لحالة SMC

    def test_no_duplicate_on_same_candle_or_cooldown(self):
        e = make_engine({"AAA/USDT": S.range_data()})
        e.run_cycle(["AAA/USDT"])
        e.run_cycle(["AAA/USDT"])
        self.assertEqual(len(e.notifier.sent), 1)
        # حتى لو مُسحت last_eval: المعرّف مكرر/التهدئة فعّالة
        e.state.section()["last_eval"].clear()
        e.run_cycle(["AAA/USDT"])
        self.assertEqual(len(e.notifier.sent), 1)

    def test_duplicate_blocked_after_restart_via_persisted_state(self):
        e1 = make_engine({"AAA/USDT": S.range_data()})
        e1.run_cycle(["AAA/USDT"])
        store2 = FakeStore()
        store2.data = json.loads(json.dumps(e1.store.data))
        mock.patch.stopall()
        e2 = make_engine({"AAA/USDT": S.range_data()}, store=store2)
        e2.run_cycle(["AAA/USDT"])
        self.assertEqual(len(e2.notifier.sent), 0)

    def test_excluded_symbols_never_evaluated(self):
        e = make_engine({"USDC/USDT": S.range_data()})
        out = e.run_cycle(["USDC/USDT"])
        self.assertEqual(out["evaluated"], 0)

    def test_illiquid_or_wide_spread_rejected_and_logged(self):
        e = make_engine({"AAA/USDT": S.range_data()}, ticker={**GOOD_TICKER, "quoteVolume": 100_000.0})
        out = e.run_cycle(["AAA/USDT"])
        self.assertEqual(out["signals"], 0)
        self.assertTrue(any(ev["outcome"] == "REJECTED" and ev["reason"].startswith("low_liquidity") for ev in e.events))
        mock.patch.stopall()
        e = make_engine({"AAA/USDT": S.range_data()}, ticker={**GOOD_TICKER, "ask": 98.9})
        self.assertEqual(e.run_cycle(["AAA/USDT"])["signals"], 0)

    def test_price_drift_cancels_signal_and_is_not_resent(self):
        e = make_engine({"AAA/USDT": S.range_data()}, ticker={**GOOD_TICKER, "last": 99.5})
        out = e.run_cycle(["AAA/USDT"])
        self.assertEqual(out["signals"], 0)
        self.assertTrue(any(ev["outcome"] == "CANCELLED" for ev in e.events))
        sid = [ev["signal_id"] for ev in e.events if ev["outcome"] == "CANCELLED"][0]
        self.assertTrue(e.state.is_duplicate(sid))
        mock.patch.stopall()
        e2 = make_engine({"AAA/USDT": S.range_data()}, ticker={**GOOD_TICKER, "last": 90.0}, store=e.store)
        e2.run_cycle(["AAA/USDT"])
        self.assertEqual(len(e2.notifier.sent), 0)

    def test_telegram_failure_does_not_mark_sent(self):
        e = make_engine({"AAA/USDT": S.range_data()}, notifier=FakeNotifier(ok=False))
        out = e.run_cycle(["AAA/USDT"])
        self.assertEqual(out["signals"], 0)
        self.assertEqual(e.trades, [])
        self.assertEqual(e.state.signals_today(), 0)
        self.assertEqual(e.state.last_eval("AAA/USDT"), 0)           # ستُعاد المحاولة

    def test_warns_when_trade_not_saved(self):
        e = make_engine({"AAA/USDT": S.range_data()}, trade_ok=False)
        e.run_cycle(["AAA/USDT"])
        self.assertEqual(len(e.notifier.sent), 1)
        self.assertTrue(e.notifier.texts)

    def test_error_in_one_symbol_does_not_stop_others(self):
        e = make_engine({"BAD/USDT": RuntimeError("api"), "AAA/USDT": S.range_data()})
        out = e.run_cycle(["BAD/USDT", "AAA/USDT"])
        self.assertEqual(out["errors"], 1)
        self.assertEqual(out["signals"], 1)
        # الرمز المعطوب لا يُعاد قبل انتهاء فترة التراجع
        e.provider.calls = 0
        e.run_cycle(["BAD/USDT"])
        self.assertEqual(e.provider.calls, 0)

    def test_backoff_exception_propagates(self):
        e = make_engine({"AAA/USDT": Boom("ban")})
        with self.assertRaises(Boom):
            e.run_cycle(["AAA/USDT"])

    def test_unknown_regime_runs_nothing(self):
        e = make_engine({"AAA/USDT": S.range_data()}, regime_state=MarketState(regime=UNKNOWN, allowed=()))
        out = e.run_cycle(["AAA/USDT"])
        self.assertEqual((out["evaluated"], len(e.notifier.sent)), (0, 0))

    def test_disabled_flag(self):
        e = make_engine({"AAA/USDT": S.range_data()}, cfg=cfg_with(ENABLED=False))
        self.assertEqual(e.run_cycle(["AAA/USDT"]), {"skipped": "disabled"})

    def test_risk_limits_block(self):
        rows = [dict(source="BUY_ENGINE", status="OPEN", position_usdt=50.0, id=i) for i in (1, 2)]
        e = make_engine({"AAA/USDT": S.range_data()}, rows=rows)
        out = e.run_cycle(["AAA/USDT"])
        self.assertEqual(out["skipped"], "max_open_trades_reached")
        self.assertEqual(len(e.notifier.sent), 0)

    def test_daily_cap_enforced_within_cycle(self):
        c = cfg_with(MAX_SIGNALS_PER_DAY=1)
        e = make_engine({"AAA/USDT": S.range_data(), "BBB/USDT": S.range_data()}, cfg=c)
        e.run_cycle(["AAA/USDT", "BBB/USDT"])
        self.assertEqual(len(e.notifier.sent), 1)

    def test_bad_data_symbol_skipped_without_signal(self):
        d = S.range_data()
        d.df1h = d.df1h.iloc[-20:]
        e = make_engine({"AAA/USDT": d})
        out = e.run_cycle(["AAA/USDT"])
        self.assertEqual(out["signals"], 0)
        self.assertIn("data_quality_1h", out["rejections"])

    def test_forming_candle_not_used(self):
        """شمعة 15M جارية بقيمة شاذة لا تغيّر القرار ولا تُستخدم."""
        d = S.range_data()
        forming = d.df15.iloc[[-1]].copy()
        forming.index = forming.index + pd.Timedelta(minutes=15)
        forming.iloc[0, forming.columns.get_loc("close")] = 10.0
        forming.iloc[0, forming.columns.get_loc("low")] = 9.0
        d.df15 = pd.concat([d.df15, forming])
        e = make_engine({"AAA/USDT": d})
        out = e.run_cycle(["AAA/USDT"])
        self.assertEqual(out["signals"], 1)
        self.assertAlmostEqual(e.notifier.sent[0]["entry"], 97.5)

    def test_only_allowed_strategies_run(self):
        # BULLISH لا يسمح بـRANGE_REBOUND => بيانات النطاق لا تُنتج إشارة
        e = make_engine({"AAA/USDT": S.range_data()}, regime_state=S.regime(BULLISH))
        self.assertEqual(e.run_cycle(["AAA/USDT"])["signals"], 0)

    def test_weak_entry_rejected_by_score_gate(self):
        # Capitulation تجتاز الشروط الإلزامية لكن دخولها بعيد عن القاع => التقييم < الحد الأدنى => لا إرسال
        t = {"quoteVolume": 10e6, "bid": 96.19, "ask": 96.21, "last": 96.2}
        e = make_engine({"AAA/USDT": S.capitulation_data()}, regime_state=S.regime(RECOVERY), ticker=t)
        out = e.run_cycle(["AAA/USDT"])
        self.assertEqual(out["signals"], 0)
        self.assertIn("score_below_min", out["rejections"])
        self.assertTrue(any(ev["reason"].startswith("score_below_min") for ev in e.events))

    def test_range_signal_is_independent_of_smc_state(self):
        e = make_engine({"AAA/USDT": S.range_data()}, regime_state=S.regime(RANGE))
        e.store.data["sent_signals"] = {"AAA/USDT": 9e12}        # SMC في Cooldown لهذا الرمز
        out = e.run_cycle(["AAA/USDT"])
        self.assertEqual(out["signals"], 1, out)
        self.assertEqual(e.notifier.sent[0]["strategy_name"], RANGE_REBOUND)

    def test_run_lock_prevents_parallel_cycles(self):
        e = make_engine({"AAA/USDT": S.range_data()})
        self.assertTrue(BuyEngine._RUN_LOCK.acquire(blocking=False))
        try:
            self.assertEqual(e.run_cycle(["AAA/USDT"]), {"skipped": "already_running"})
        finally:
            BuyEngine._RUN_LOCK.release()


class TestFlowAndReuse(unittest.TestCase):
    def tearDown(self):
        mock.patch.stopall()

    def _engine(self, flow_fn):
        e = make_engine({"AAA/USDT": S.range_data()})
        e.flow_fn = flow_fn
        return e

    def test_taker_flow_is_optional_bonus_only(self):
        base = self._engine(None); base.run_cycle(["AAA/USDT"])
        mock.patch.stopall()
        flow = self._engine(lambda s, tf: {"delta_ratio": 0.4}); flow.run_cycle(["AAA/USDT"])
        mock.patch.stopall()
        down = self._engine(lambda s, tf: {"delta_ratio": -0.5}); down.run_cycle(["AAA/USDT"])
        b, f, d = (x.notifier.sent[0] for x in (base, flow, down))
        self.assertGreaterEqual(f["score"], b["score"])          # تدفق شراء قوي لا يخفض التقييم
        self.assertLessEqual(d["score"], b["score"])
        self.assertEqual(len(down.notifier.sent), 1)             # تدفق سلبي وحده لا يرفض إشارة سليمة
        self.assertAlmostEqual(f["metrics"]["taker_delta_ratio"], 0.4)

    def test_flow_failure_is_ignored_and_backoff_propagates(self):
        def bad(s, tf): raise RuntimeError("klines")
        e = self._engine(bad); e.run_cycle(["AAA/USDT"])
        self.assertEqual(len(e.notifier.sent), 1)
        mock.patch.stopall()
        def ban(s, tf): raise Boom("ban")
        e2 = self._engine(ban)
        with self.assertRaises(Boom):
            e2.run_cycle(["AAA/USDT"])
        mock.patch.stopall()
        e3 = self._engine(lambda s, tf: None); e3.run_cycle(["AAA/USDT"])     # None (كما تُرجع exchange عند الفشل)
        self.assertEqual(len(e3.notifier.sent), 1)

    def test_provider_reuses_smc_btc_1h_without_request(self):
        calls = []

        class Ex:
            def fetch_ohlcv_df(self, sym, tf, limit=100):
                calls.append((sym, tf)); return S.btc_flat()

        p = ExchangeDataProvider(Ex(), CFG, clock=lambda: S.NOW.timestamp(), btc_symbol="BTC/USDT")
        p.bind_cycle({}, S.btc_flat())
        p.get_1h("BTC/USDT")
        self.assertEqual(calls, [])
        p.bind_cycle({}, None)
        p.get_1h("BTC/USDT")
        self.assertEqual(calls, [("BTC/USDT", "1h")])


class TestProvider(unittest.TestCase):
    def test_provider_caches_1h_and_reuses_smc_15m(self):
        calls = []

        class Ex:
            def fetch_ohlcv_df(self, sym, tf, limit=100):
                calls.append((sym, tf))
                return S.capitulation_data().df1h if tf == "1h" else S.capitulation_data().df15

        t = [S.NOW.timestamp()]
        p = ExchangeDataProvider(Ex(), CFG, df15_cache={"A/USDT": S.capitulation_data().df15}, clock=lambda: t[0])
        p.get_15m("A/USDT")
        self.assertEqual(calls, [])                      # من كاش SMC بلا طلب جديد
        p.get_1h("A/USDT"); p.get_1h("A/USDT")
        self.assertEqual([c for c in calls if c[1] == "1h"], [("A/USDT", "1h")])
        p.get_15m("B/USDT"); p.get_15m("B/USDT")
        self.assertEqual(len([c for c in calls if c[1] == "15m"]), 1)


if __name__ == "__main__":
    unittest.main()
