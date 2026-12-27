"""
risk_engine.py
==============
الطبقات 10-12: Stop Loss البنيوي، هدف الربح (أقرب سيولة معاكسة)، Net RR
بعد خصم التكاليف، ثم Expected Value.
"""

from __future__ import annotations
from config import Config
from indicators import atr, find_significant_swing_highs, find_swing_highs, find_swing_lows


def compute_stop_loss(sweep_low: float, atr_val: float, leg_high: float | None = None) -> float:
    """
    SL_MODE:
      ATR    : sweep_low - 0.3*ATR                   (السلوك القديم، الافتراضي)
      FIB    : sweep_low - 5% من طول الساق            (مواصفات ICT)
      HYBRID : الأوسع (الأدنى) بين الاثنين
    """
    atr_sl = sweep_low - Config.SL_BUFFER_ATR_MULT * atr_val
    mode = getattr(Config, "SL_MODE", "ATR")
    if mode == "ATR" or not leg_high or leg_high <= sweep_low:
        return atr_sl
    fib_sl = sweep_low - Config.SL_FIB_EXT * (leg_high - sweep_low)
    return fib_sl if mode == "FIB" else min(atr_sl, fib_sl)


def compute_h1_levels(df_1h, entry: float) -> dict | None:
    """
    الوقف تحت أقرب قاع مؤكد أسفل الدخول، وTP1 عند أقرب قمة مؤكدة فوقه،
    وTP2 عند القمة التالية (فريم الساعة). يُرجع None إن لم يوجد قاع أو قمة.
    """
    if df_1h is None or len(df_1h) < 30:
        return None
    lb = Config.H1_SWING_LOOKBACK
    lows = [float(df_1h["low"].iloc[i]) for i in find_swing_lows(df_1h, lookback=lb)]
    highs = [float(df_1h["high"].iloc[i]) for i in find_swing_highs(df_1h, lookback=lb)]
    lows = [x for x in lows if x < entry]
    highs = sorted(x for x in highs if x > entry)
    if not lows or not highs:
        return None
    a = float(atr(df_1h, 14).iloc[-1])
    sl = max(lows) - Config.H1_SL_BUFFER_ATR * a
    tp1 = highs[0]
    tp2 = next((x for x in highs if x > tp1), tp1 + (entry - sl))
    return {"sl": sl, "tp1": tp1, "tp2": tp2}


def compute_fib_targets(entry: float, sl: float, leg_low, leg_high) -> dict | None:
    """
    TP1 = max(قمة الموجة, 1R)
    TP2 = max(قمة + TP2_EXT*Range, TP2_MIN_R)
    TP3 = max(قمة + TP3_EXT*Range, TP2 + TP3_MIN_GAP_R)
    يُرجع None إن تعذّر تحديد الساق (فيعود المنطق القديم تلقائيًا).
    """
    risk = entry - sl
    if risk <= 0 or not leg_low or not leg_high or leg_high <= leg_low:
        return None
    rng = leg_high - leg_low
    tp1 = max(leg_high, entry + Config.TP1_R_MULTIPLE * risk)
    tp2 = max(leg_high + Config.TP2_EXT * rng, entry + Config.TP2_MIN_R * risk)
    tp3 = max(leg_high + Config.TP3_EXT * rng, tp2 + Config.TP3_MIN_GAP_R * risk)
    return {"tp1": tp1, "tp2": tp2, "tp3": tp3}


def find_opposing_liquidity(df_htf, entry_price: float, atr_htf, lookback: int | None = None, min_price: float | None = None) -> float | None:
    """
    أقرب Swing High **ذو دلالة بنيوية حقيقية** (بروز كافٍ عن أقرب قاع محلي،
    بمعيار ATR) فوق entry_price على فريم أعلى (مثلاً 4H) كهدف TP2 -- بدل
    find_swing_highs الخام التي كانت تسمح باختيار أي قمة عابرة/ضجيج كهدف،
    ما يُنتج net_rr منخفضًا بشكل مصطنع لا علاقة له بجودة الصفقة الفعلية.
    يُرجع None إن لم يوجد مرشح ذو دلالة كافية.
    """
    lookback = lookback or Config.OPPOSING_LIQUIDITY_LOOKBACK
    idxs = find_significant_swing_highs(
        df_htf,
        atr_series=atr_htf,
        lookback=lookback,
        min_prominence_atr=Config.OPPOSING_LIQUIDITY_MIN_PROMINENCE_ATR,
    )
    floor = max(entry_price, min_price) if min_price is not None else entry_price
    candidates = [
        float(df_htf["high"].iloc[i]) for i in idxs if float(df_htf["high"].iloc[i]) >= floor
    ]
    
    if not candidates:
        return None
    return min(candidates)

def _total_cost_pct(spread_pct, execution_impact_pct, fee_pct=None, extra_slippage_pct=None) -> float:
    fee_pct = Config.TAKER_FEE_PCT if fee_pct is None else fee_pct
    extra_slippage_pct = (
        Config.ESTIMATED_SLIPPAGE_PCT if extra_slippage_pct is None else extra_slippage_pct
    )
    return (2 * fee_pct) + max(spread_pct, 0) + max(execution_impact_pct, 0) + extra_slippage_pct
    
def compute_net_rr(
    entry: float,
    sl: float,
    tp: float,
    spread_pct: float,
    execution_impact_pct: float,
    fee_pct: float | None = None,
    extra_slippage_pct: float | None = None,
) -> float | None:
    """
    Net RR = (Reward - Costs) / Risk
    Costs تشمل: رسوم ذهاب وعودة + spread المُقاس فعليًا + execution impact + slippage تقديري إضافي.
    """
    fee_pct = Config.TAKER_FEE_PCT if fee_pct is None else fee_pct
    extra_slippage_pct = (
        Config.ESTIMATED_SLIPPAGE_PCT if extra_slippage_pct is None else extra_slippage_pct
    )

    risk = entry - sl
    reward = tp - entry
    if risk <= 0:
        return None

    total_cost_pct = _total_cost_pct(spread_pct, execution_impact_pct, fee_pct, extra_slippage_pct)
    cost_amount = entry * (total_cost_pct / 100.0)
    net_reward = reward - cost_amount
    return net_reward / risk

def compute_blended_net_rr(
    entry: float, sl: float, tp1: float, tp2: float,
    spread_pct: float, execution_impact_pct: float,
    tp1_close_pct: float | None = None,
    fee_pct: float | None = None, extra_slippage_pct: float | None = None,
) -> float | None:
    """Net RR على هدف مرجّح: w1 عند TP1 و(1-w1) عند TP2. التكلفة تُخصم مرة واحدة فقط."""
    if tp1_close_pct is None:
        tp1_close_pct = Config.TP1_CLOSE_PCT_FIB if getattr(Config, "USE_FIB_TARGETS", False) else Config.TP1_CLOSE_PCT
    w1 = max(0.0, min(100.0, tp1_close_pct)) / 100.0
    blended_tp = entry + w1 * (tp1 - entry) + (1.0 - w1) * (tp2 - entry)
    return compute_net_rr(entry, sl, blended_tp, spread_pct, execution_impact_pct, fee_pct, extra_slippage_pct)


def compute_cost_r(entry, sl, spread_pct, execution_impact_pct, fee_pct=None, extra_slippage_pct=None) -> float | None:
    """التكلفة الكلية بوحدة R (= cost_amount / risk)."""
    risk = entry - sl
    if risk <= 0:
        return None
    return entry * (_total_cost_pct(spread_pct, execution_impact_pct, fee_pct, extra_slippage_pct) / 100.0) / risk
    
def compute_expected_value(
    win_prob: float | None = None,
    avg_win_r: float | None = None,
    avg_loss_r: float | None = None,
    cost_r: float = 0.0,
) -> float:
    """
    EV = P(win) * AvgWin - P(loss) * AvgLoss - Costs
    القيم الافتراضية تُؤخذ من إحصائيات تاريخية (يجب تحديثها من نتائج الـbacktest الفعلي).
    """
    win_prob = Config.HIST_WIN_PROBABILITY if win_prob is None else win_prob
    avg_win_r = Config.HIST_AVG_WIN_R if avg_win_r is None else avg_win_r
    avg_loss_r = Config.HIST_AVG_LOSS_R if avg_loss_r is None else avg_loss_r
    return win_prob * avg_win_r - (1 - win_prob) * avg_loss_r - cost_r

def estimate_win_probability(score: float) -> float:
    p = Config.PWIN_BASE + ((score - 50.0) / 100.0) * Config.PWIN_DELTA
    return max(Config.PWIN_MIN, min(Config.PWIN_MAX, p))


def compute_trade_ev(score: float, net_rr: float, cost_r: float) -> float:
    """
    EV = P*NetRR - (1-P)*(1+cost_r). الربح صافٍ أصلًا، والتكلفة تُضاف للخسارة،
    فلا تُخصم مرتين. تُعيد استخدام compute_expected_value بدون تعديلها.
    """
    p = estimate_win_probability(score) if Config.EV_USE_SCORE_PWIN else None
    return compute_expected_value(win_prob=p, avg_win_r=net_rr, avg_loss_r=1.0 + cost_r, cost_r=0.0)
