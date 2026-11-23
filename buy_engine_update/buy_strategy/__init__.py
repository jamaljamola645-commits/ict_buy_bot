"""
buy_strategy -- محرك Spot Buy Only مستقل وموازٍ لاستراتيجية SMC.

لا يحتوي أي منطق SMC، ولا يعدّل سلوكه. الاستيرادات هنا خفيفة عمدًا (لا اتصالات شبكة/قاعدة بيانات عند الاستيراد).
"""

from .engine import BuyEngine, ExchangeDataProvider   # noqa: F401
from .signal_state import BuyStateManager, make_signal_id   # noqa: F401
from .models import (   # noqa: F401
    MarketState, SymbolData, SetupResult, BuySignal, STRATEGIES, REGIMES, DISPLAY_NAMES, SOURCE,
)
from . import stats   # noqa: F401
