"""
buy_strategy/risk.py
====================
الدخول ووقف الخسارة والأهداف وحجم المركز وحدود المخاطرة للمحرك الجديد.
مستقل عن risk_engine.py الخاص بـSMC (لا يستورده ولا يعدّله).

* الأسعار والأحجام تقديرية: التنفيذ الفعلي يتأثر بالانزلاق والرسوم وقيود Binance للرمز.
* RR محسوب إلى TP2 (الهدف الأبعد)، وTP1 لا يقل عن MIN_TP1_R.
* الوقف = مستوى الإبطال - هامش ATR. لا يُبعَد الوقف لتحسين فرص النجاة، وإن كان قريبًا من الضوضاء تُرفض الصفقة.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class RiskState:
    """لقطة المخاطرة الحالية (تُملأ من قاعدة البيانات/الحالة)."""
    open_trades: int = 0
    open_notional_usdt: float = 0.0
    loss_today_usdt: float = 0.0          # خسائر تقديرية مغلقة اليوم (قيمة موجبة)
    loss_week_usdt: float = 0.0
    signals_today: int = 0


def check_limits(rs: RiskState, cfg) -> str | None:
    """يُرجع سبب المنع أو None."""
    cap = cfg.CAPITAL_USDT
    if cfg.MAX_SIGNALS_PER_DAY and rs.signals_today >= cfg.MAX_SIGNALS_PER_DAY:
        return "daily_signal_cap_reached"
    if cfg.MAX_OPEN_TRADES and rs.open_trades >= cfg.MAX_OPEN_TRADES:
        return "max_open_trades_reached"
    if cfg.MAX_DAILY_LOSS_PCT and rs.loss_today_usdt >= cap * cfg.MAX_DAILY_LOSS_PCT / 100.0:
        return "daily_loss_limit_reached"
    if cfg.MAX_WEEKLY_LOSS_PCT and rs.loss_week_usdt >= cap * cfg.MAX_WEEKLY_LOSS_PCT / 100.0:
        return "weekly_loss_limit_reached"
    return None


def pick_targets(entry: float, risk: float, candidates: list, cfg):
    """
    يختار TP1/TP2 من أهداف بنيوية فوق الدخول.
    TP2: أقرب هدف يحقق MIN_RR على الأقل. TP1: أقرب هدف دون TP2 يحقق MIN_TP1_R، وإلا entry + MIN_TP1_R×R.
    يُرجع (tp1, tp1_label, tp2, tp2_label) أو (None, ..., reason).
    """
    cands = sorted({round(float(p), 12): l for p, l in candidates if p and p > entry}.items())
    tp2 = next(((p, l) for p, l in cands if (p - entry) / risk >= cfg.MIN_RR), None)
    if tp2 is None:
        best = max(((p - entry) / risk for p, _ in cands), default=0.0)
        return None, "", None, "", f"rr_below_min:{best:.2f}<{cfg.MIN_RR}"
    tp1 = next(((p, l) for p, l in cands if p < tp2[0] and (p - entry) / risk >= cfg.MIN_TP1_R), None)
    if tp1 is None:
        p1 = entry + cfg.MIN_TP1_R * risk
        if p1 >= tp2[0]:
            return None, "", None, "", "no_room_for_tp1"
        tp1 = (p1, f"{cfg.MIN_TP1_R:g}R")
    return tp1[0], tp1[1], tp2[0], tp2[1], ""


def build_trade_plan(setup, atr_1h: float, atr_15m: float, cfg, rs: RiskState, df1h=None):
    """
    يُرجع (plan, None) أو (None, reason). plan قاموس: stop, tp1, tp2, rr_tp1, rr_tp2, stop_pct,
    risk_usdt (فعلي بعد التقييد)، qty، notional.
    """
    entry, inv = float(setup.entry), float(setup.invalidation)
    if not (entry > 0 and inv > 0 and atr_1h > 0 and atr_15m > 0):
        return None, "invalid_inputs"
    stop = inv - cfg.SL_BUFFER_ATR1H * atr_1h
    if stop <= 0 or stop >= entry:
        return None, "invalid_stop"
    # وقف الساعة: أقرب قاع مؤكد يبعد H1_MIN_SL_PCT على الأقل، ولا يكون أضيق من وقف الاستراتيجية
    h1 = None
    if df1h is not None:
        from risk_engine import compute_h1_levels   # نفس قاعدة محرك SMC (الجذر)
        h1 = compute_h1_levels(df1h, entry, current_sl=stop)
        if h1:
            stop = h1["sl"]
    risk = entry - stop
    stop_pct = risk / entry * 100.0
    if stop_pct < cfg.MIN_STOP_PCT:
        return None, f"stop_too_tight_pct:{stop_pct:.3f}"
    if risk < cfg.MIN_STOP_ATR15 * atr_15m:
        return None, f"stop_inside_noise:{risk / atr_15m:.2f}ATR15"
    if stop_pct > cfg.MAX_STOP_PCT:
        return None, f"stop_too_wide_pct:{stop_pct:.2f}"

    if h1:
        tp1, l1, tp2, l2 = h1["tp1"], "هدف 1H (1R+)", h1["tp2"], "هدف 1H (2R+)"
    else:
        tp1, l1, tp2, l2, why = pick_targets(entry, risk, setup.targets, cfg)
        if why:
            return None, why

    # ---- حجم المركز: الخسارة عند الوقف تشمل الرسوم والانزلاق على الجهتين ----
    cost_per_unit = (cfg.FEE_PCT + cfg.SLIPPAGE_PCT) / 100.0 * (entry + stop)
    loss_per_unit = risk + cost_per_unit
    risk_target = cfg.CAPITAL_USDT * cfg.RISK_PER_TRADE_PCT / 100.0
    qty = risk_target / loss_per_unit
    notional = qty * entry

    deployable = cfg.CAPITAL_USDT * (1.0 - cfg.MIN_CASH_RESERVE_PCT / 100.0) - (0.0 if getattr(cfg, "UNLIMITED_CASH", False) else rs.open_notional_usdt)
    cap_notional = min(cfg.CAPITAL_USDT * cfg.MAX_POSITION_PCT / 100.0, deployable)
    if cap_notional < cfg.MIN_NOTIONAL_USDT:
        return None, "insufficient_available_cash"
    if notional > cap_notional:
        notional = cap_notional
        qty = notional / entry
    if notional < cfg.MIN_NOTIONAL_USDT:
        return None, f"position_too_small:{notional:.2f}USDT"

    return {
        "stop": stop, "tp1": tp1, "tp1_label": l1, "tp2": tp2, "tp2_label": l2,
        "rr_tp1": (tp1 - entry) / risk, "rr_tp2": (tp2 - entry) / risk,
        "stop_pct": stop_pct, "risk_usdt": qty * loss_per_unit, "qty": qty, "notional": notional,
        "est_cost_usdt": qty * cost_per_unit,
    }, None
