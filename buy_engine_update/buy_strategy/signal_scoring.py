"""
buy_strategy/signal_scoring.py
==============================
تقييم من 100 نقطة لكل إعداد بأوزان خاصة بكل استراتيجية (BuyConfig.SCORE_WEIGHTS).
التقييم لا يُغني عن الشروط الإلزامية: setups.py يرفض أولًا، ثم يأتي التقييم.
"""

from __future__ import annotations

from .models import SCORE_COMPONENTS


def clip01(x) -> float:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return 0.0
    if x != x:
        return 0.0
    return 0.0 if x < 0 else 1.0 if x > 1 else x


def compute_score(strategy: str, components: dict, cfg) -> tuple[float, dict]:
    """يُرجع (المجموع 0..100، تفصيل النقاط لكل عنصر)."""
    weights = cfg.SCORE_WEIGHTS.get(strategy)
    if not weights:
        raise KeyError(f"no score weights for strategy {strategy}")
    total_w = sum(weights.values())
    detail = {}
    total = 0.0
    for k in SCORE_COMPONENTS:
        w = float(weights.get(k, 0))
        pts = w * clip01(components.get(k, 0.0))
        detail[k] = round(pts, 2)
        total += pts
    scaled = total / total_w * 100.0 if total_w else 0.0
    return round(scaled, 1), detail


def grade_for(score: float, cfg) -> str | None:
    """A / B، وNone تعني أقل من الحد الأدنى للإرسال (لا تُرسل الإشارات الضعيفة)."""
    floor = max(cfg.GRADE_B_MIN, cfg.MIN_SCORE)
    if score < floor:
        if getattr(cfg, "SEND_ALL_SCORES", False):
            return "C"                  # وضع الاختبار: يُرسل ويوسم ضعيفاً
        return None                     # تحت الحد الأدنى للإرسال
    return "A" if score >= max(cfg.GRADE_A_MIN, floor) else "B"
