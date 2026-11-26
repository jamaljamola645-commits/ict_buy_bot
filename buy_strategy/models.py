"""
buy_strategy/models.py
======================
أنواع بيانات موحّدة للمحرك الجديد (حالة السوق، نتيجة الإعداد، الإشارة) لتفادي اختلاف أسماء الحقول.
Spot فقط: الاتجاه الوحيد المسموح LONG.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Optional

import pandas as pd

SOURCE = "BUY_ENGINE"
DIRECTION = "LONG"          # لا Short ولا مشتقات في هذا المحرك

# حالات السوق
BULLISH, BEARISH, RANGE, HIGH_VOLATILITY, CRASH, RECOVERY, UNKNOWN = (
    "BULLISH", "BEARISH", "RANGE", "HIGH_VOLATILITY", "CRASH", "RECOVERY", "UNKNOWN",
)
REGIMES = (BULLISH, BEARISH, RANGE, HIGH_VOLATILITY, CRASH, RECOVERY, UNKNOWN)

# أسماء الاستراتيجيات
CAPITULATION = "CAPITULATION_REVERSAL"
RELIEF = "BEAR_RELIEF_RALLY"
RS_BREAKOUT = "RS_BREAKOUT"
RANGE_REBOUND = "RANGE_REBOUND"
STRATEGIES = (CAPITULATION, RELIEF, RS_BREAKOUT, RANGE_REBOUND)

DISPLAY_NAMES = {
    CAPITULATION: "Capitulation Reversal",
    RELIEF: "Bear Market Relief Rally",
    RS_BREAKOUT: "Relative Strength Breakout",
    RANGE_REBOUND: "Volatility Range Rebound",
}

SCORE_COMPONENTS = ("regime", "structure", "momentum", "volume", "rel_strength", "zone", "liquidity")


@dataclass
class MarketState:
    regime: str = UNKNOWN
    allowed: tuple = ()
    btc_crash_active: bool = False
    btc_stabilizing: bool = False
    breadth_pct: Optional[float] = None
    reasons: list = field(default_factory=list)
    details: dict = field(default_factory=dict)
    computed_at: str = ""


@dataclass
class SymbolData:
    """شموع مغلقة فقط لكل إطار."""
    symbol: str
    df15: pd.DataFrame
    df1h: pd.DataFrame
    df4h: Optional[pd.DataFrame]
    btc_1h: Optional[pd.DataFrame]


@dataclass
class SetupResult:
    strategy: str
    passed: bool = False
    reason: str = ""                       # سبب الرفض (كود) عند passed=False
    reasons: list = field(default_factory=list)   # أسباب القبول (نص إنجليزي للتلغرام)
    entry: float = 0.0
    invalidation: float = 0.0              # كسره يُبطل فكرة الصفقة (الوقف الفعلي يُحسب في risk.py)
    invalidation_text: str = ""
    targets: list = field(default_factory=list)    # [(price, label)] أسعار فوق الدخول (تُرتّب لاحقًا)
    components: dict = field(default_factory=dict)  # 0..1 لكل عنصر تقييم (بدون liquidity)
    metrics: dict = field(default_factory=dict)
    candle_ts: str = ""                    # آخر شمعة 15M مغلقة
    atr_1h: float = 0.0
    atr_15m: float = 0.0


@dataclass
class BuySignal:
    signal_id: str
    symbol: str
    strategy_name: str
    setup_type: str
    market_regime: str
    timeframe: str
    entry_price: float
    stop_loss: float
    take_profit_1: float
    take_profit_2: float
    rr_tp1: float
    rr_tp2: float
    stop_pct: float
    score: float
    grade: str
    created_at: str
    candle_ts: str
    risk_usdt: float
    position_qty: float
    position_usdt: float
    reasons: list = field(default_factory=list)
    invalidation: str = ""
    components: dict = field(default_factory=dict)
    tp1_label: str = ""
    tp2_label: str = ""
    breadth_pct: Optional[float] = None
    btc_regime_status: str = ""
    status: str = "SENT"
    source: str = SOURCE
    direction: str = DIRECTION
    is_buy_engine: bool = True

    def to_dict(self) -> dict:
        d = asdict(self)
        # حقول متوافقة مع مسار الإشارات الحالي (add_trade / notifier)
        d.update(
            symbol=self.symbol, entry=self.entry_price, sl=self.stop_loss,
            tp1=self.take_profit_1, tp2=self.take_profit_2, tp3=None,
            rating=self.grade,
        )
        return d
