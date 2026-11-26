"""
buy_strategy/stats.py
=====================
نتائج المحرك الجديد منفصلة عن SMC: تُحسب من صفوف active_trades التي source='BUY_ENGINE' فقط.

نموذج الحساب (تقديري -- ليس بيانات تنفيذ حقيقية):
  * يُغلق TP1_CLOSE_PCT% من المركز عند TP1، والباقي عند TP2 / الوقف / سعر الدخول (BE) حسب closed_reason.
  * التكلفة = 2 × (FEE_PCT + SLIPPAGE_PCT) من قيمة المركز (ذهابًا وإيابًا).
  * pnl_usdt_est = position_usdt × net% -- مقدَّر فقط ولا يُعتبر ربحًا/خسارة محققة حقيقية.
  * الإشارات التي لم تُنفَّذ (MISSED / UNFILLED_EXPIRED) تُستبعد من الأداء ولا تُخلط بالمنفَّذة.
"""

from __future__ import annotations

import math
from collections import defaultdict

NOT_EXECUTED = {"MISSED", "UNFILLED_EXPIRED"}


def _f(x, default=None):
    try:
        v = float(x)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def trade_outcome(row: dict, cfg) -> dict:
    """يُرجع قاموسًا: state (OPEN/CLOSED/NOT_EXECUTED/UNKNOWN) + exit_price/exit_reason/pnl_percent/r_multiple/pnl_usdt_est."""
    status = row.get("status")
    if status == "OPEN":
        return {"state": "OPEN"}
    reason = row.get("closed_reason")
    if reason in NOT_EXECUTED:
        return {"state": "NOT_EXECUTED", "exit_reason": reason}
    entry, sl, tp1, tp2 = (_f(row.get(k)) for k in ("entry", "sl", "tp1", "tp2"))
    if not all(v and v > 0 for v in (entry, sl, tp1, tp2)):
        return {"state": "UNKNOWN", "exit_reason": reason}
    f = cfg.TP1_CLOSE_PCT / 100.0
    g = lambda p: (p - entry) / entry * 100.0   # noqa: E731
    tp1_hit = bool(row.get("tp1_hit"))
    if reason == "SL":
        gross = f * g(tp1) + (1 - f) * g(sl) if tp1_hit else g(sl)
        exit_price = sl
    elif reason == "BE":
        gross, exit_price = f * g(tp1), entry
    elif reason == "ALL_TARGETS":
        gross, exit_price = f * g(tp1) + (1 - f) * g(tp2), tp2
    else:
        return {"state": "UNKNOWN", "exit_reason": reason}
    cost = 2.0 * (cfg.FEE_PCT + cfg.SLIPPAGE_PCT)
    net = gross - cost
    risk_pct = (entry - sl) / entry * 100.0
    pos = _f(row.get("position_usdt"))
    return {
        "state": "CLOSED", "exit_price": exit_price, "exit_reason": reason,
        "pnl_percent_gross": gross, "pnl_percent": net, "cost_percent": cost,
        "r_multiple": net / risk_pct if risk_pct > 0 else None,
        "pnl_usdt_est": pos * net / 100.0 if pos else None,
    }


def _summary(outcomes: list[dict], n_signals: int) -> dict:
    closed = [o for o in outcomes if o["state"] == "CLOSED"]
    wins = [o["pnl_percent"] for o in closed if o["pnl_percent"] > 0]
    losses = [o["pnl_percent"] for o in closed if o["pnl_percent"] < 0]
    flat = len(closed) - len(wins) - len(losses)
    decided = len(wins) + len(losses)
    gross_win, gross_loss = sum(wins), -sum(losses)
    pnl_seq = [o["pnl_percent"] for o in closed]
    peak = cum = dd = 0.0
    for p in pnl_seq:
        cum += p
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    return {
        "signals": n_signals,
        "open": sum(1 for o in outcomes if o["state"] == "OPEN"),
        "closed": len(closed),
        "wins": len(wins), "losses": len(losses), "flat": flat,
        "win_rate": (len(wins) / decided * 100.0) if decided else None,
        "avg_win_pct": (gross_win / len(wins)) if wins else None,
        "avg_loss_pct": (-gross_loss / len(losses)) if losses else None,
        "profit_factor": (gross_win / gross_loss) if gross_loss > 0 else None,
        "expectancy_pct": (sum(pnl_seq) / len(pnl_seq)) if pnl_seq else None,
        "total_pnl_pct": sum(pnl_seq),
        "max_drawdown_pct": dd,
    }


def _order_key(row):
    return (str(row.get("closed_at") or ""), int(row.get("id") or 0))


def performance(rows: list[dict], cfg, group_by: str | None = None) -> dict:
    """
    أداء المحرك (أو كل استراتيجية عند group_by='strategy_name'، أو 'market_regime' / 'symbol').
    تُستبعد صفوف SMC تلقائيًا. المخرجات: {group: summary}.
    """
    buy_rows = [r for r in rows if r.get("source") == "BUY_ENGINE"]
    buy_rows.sort(key=_order_key)
    groups: dict = defaultdict(list)
    for r in buy_rows:
        key = r.get(group_by) if group_by else "ALL"
        groups[key or "UNKNOWN"].append(r)
    out = {}
    for key, rs in groups.items():
        outs = [trade_outcome(r, cfg) for r in rs]
        out[key] = _summary([o for o in outs if o["state"] != "NOT_EXECUTED"], len(rs))
    return out


def _to_epoch(ts) -> float | None:
    if ts is None:
        return None
    try:
        import pandas as pd
        t = pd.Timestamp(ts)
        t = t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
        return t.timestamp()
    except Exception:
        return None


def risk_state_from_rows(rows: list[dict], cfg, now_epoch: float, signals_today: int):
    """يبني RiskState: الصفقات المفتوحة وقيمتها، وخسائر اليوم/الأسبوع التقديرية (من الصفقات الخاسرة المغلقة فقط)."""
    from .risk import RiskState
    rs = RiskState(signals_today=signals_today)
    day_ago, week_ago = now_epoch - 86400.0, now_epoch - 7 * 86400.0
    for r in rows:
        if r.get("source") != "BUY_ENGINE":
            continue
        if r.get("status") == "OPEN":
            rs.open_trades += 1
            rs.open_notional_usdt += _f(r.get("position_usdt"), 0.0)
            continue
        o = trade_outcome(r, cfg)
        if o["state"] != "CLOSED" or not o.get("pnl_usdt_est") or o["pnl_usdt_est"] >= 0:
            continue
        t = _to_epoch(r.get("closed_at"))
        if t is None:
            continue
        loss = -o["pnl_usdt_est"]
        if t >= week_ago:
            rs.loss_week_usdt += loss
        if t >= day_ago:
            rs.loss_today_usdt += loss
    return rs


def _fmt(v, spec=".2f", na="N/A"):
    return format(v, spec) if isinstance(v, (int, float)) and v == v else na


def format_report(rows: list[dict], cfg) -> str:
    """تقرير نصي مختصر لكل استراتيجية (تقديري، بدون بيانات تنفيذ حقيقية)."""
    per = performance(rows, cfg, "strategy_name")
    if not per:
        return "📈 Spot Buy Engine: لا توجد صفقات مسجّلة بعد."
    lines = ["📈 Spot Buy Engine -- الأداء لكل استراتيجية (تقديري)"]
    for name, s in sorted(per.items()):
        lines.append(
            f"\n• {name}: إشارات={s['signals']} مغلقة={s['closed']} مفتوحة={s['open']} | "
            f"ربح={s['wins']} خسارة={s['losses']} WR={_fmt(s['win_rate'], '.0f')}%\n"
            f"  PF={_fmt(s['profit_factor'])} Expectancy={_fmt(s['expectancy_pct'], '+.2f')}% "
            f"MaxDD={_fmt(s['max_drawdown_pct'])}%"
        )
    lines.append("\n⚠️ أرقام تقديرية من إشارات بلا بيانات تنفيذ حقيقية؛ لا تُعتبر ربحًا محققًا.")
    return "\n".join(lines)
