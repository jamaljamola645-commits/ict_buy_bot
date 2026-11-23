"""
buy_strategy/ta.py
==================
أدوات شموع للمحرك الجديد.

* EMA / RSI / ATR / rolling_percentile / القمم والقيعان المؤكدة: تُستورد من indicators.py (نفس دوال SMC، بلا تكرار).
* ما يُعرَّف هنا فقط ما لا يوجد في indicators.py: الشموع المغلقة، جودة البيانات، vol_ratio (حجم ÷ متوسط 20 شمعة)،
  كفاءة الحركة، خصائص الشمعة، لمسات المستويات، القوة النسبية مقابل BTC.
  (adaptive_rvol الموجودة تحتاج ≥3 أيام من شموع 15M ومتوسط "نفس ساعة اليوم" -- أطول من 100-200 شمعة المتاحة هنا
  ومنطقها مختلف عمدًا عن "حجم مقابل متوسطه" المطلوب في المحرك الجديد، فلم تُستخدم.)

كل الدوال تعمل على شموع مغلقة فقط (استخدم closed_only قبل أي تحليل).
"""

from __future__ import annotations

import math
from typing import Iterable

import numpy as np
import pandas as pd

# إعادة استخدام مؤشرات المشروع الموجودة (indicators.py) بدل تكرارها -- نفس الصيغ المستخدمة في SMC.
# هذه الأسماء تُعاد تصديرها من هنا ليبقى باقي الحزمة يستدعيها عبر ta.* دون تغيير.
from indicators import (   # noqa: F401
    ema, rsi, atr, rolling_percentile,
    find_swing_lows as _find_swing_lows, find_swing_highs as _find_swing_highs,
)

OHLCV = ("open", "high", "low", "close", "volume")


# ----------------------------------------------------------------------
# شموع مغلقة + جودة البيانات
# ----------------------------------------------------------------------
def _utc_index(df: pd.DataFrame) -> pd.DatetimeIndex:
    idx = df.index
    if not isinstance(idx, pd.DatetimeIndex):
        idx = pd.DatetimeIndex(pd.to_datetime(idx))
    if idx.tz is None:
        idx = idx.tz_localize("UTC")
    else:
        idx = idx.tz_convert("UTC")
    return idx


def closed_only(df: pd.DataFrame | None, tf_minutes: int, now: pd.Timestamp | None = None) -> pd.DataFrame | None:
    """يُسقط الشمعة التي ما زالت تتكوّن (open + tf > now). يُرجع None إن كان الإدخال فارغًا."""
    if df is None or len(df) == 0:
        return None
    now = pd.Timestamp.now(tz="UTC") if now is None else (
        now.tz_localize("UTC") if now.tzinfo is None else now.tz_convert("UTC")
    )
    idx = _utc_index(df)
    mask = (idx + pd.Timedelta(minutes=tf_minutes)) <= now
    out = df[np.asarray(mask)]
    return out if len(out) else None


def validate_ohlcv(df: pd.DataFrame | None, min_rows: int, tf_minutes: int | None = None,
                   check_tail: int = 100, max_gap_bars: int = 3) -> tuple[bool, str]:
    """فحص جودة البيانات: أعمدة، عدد شموع، قيم صالحة، ترتيب زمني، فجوات كبيرة في آخر الشموع."""
    if df is None:
        return False, "no_data"
    missing = [c for c in OHLCV if c not in df.columns]
    if missing:
        return False, f"missing_columns:{','.join(missing)}"
    if len(df) < min_rows:
        return False, f"insufficient_candles:{len(df)}<{min_rows}"
    tail = df.iloc[-check_tail:]
    vals = tail[list(OHLCV)].to_numpy(dtype=float, na_value=np.nan)
    if not np.isfinite(vals).all():
        return False, "invalid_values_nan_or_inf"
    o, h, l, c, v = (tail[k].to_numpy(dtype=float) for k in OHLCV)
    if (l <= 0).any() or (h < l).any() or (h < np.maximum(o, c)).any() or (l > np.minimum(o, c)).any() or (v < 0).any():
        return False, "invalid_values_ohlc_inconsistent"
    try:
        idx = _utc_index(tail)
    except Exception:
        return False, "invalid_index"
    if not idx.is_monotonic_increasing or idx.has_duplicates:
        return False, "index_not_monotonic"
    if tf_minutes:
        gaps = pd.Series(idx).diff().dt.total_seconds().dropna().to_numpy() / 60.0   # مستقل عن وحدة الزمن في pandas
        if len(gaps) and gaps.max() > tf_minutes * max_gap_bars:
            return False, "gap_in_recent_candles"
    return True, "ok"


# ----------------------------------------------------------------------
# مؤشرات
# ----------------------------------------------------------------------
def vol_ratio(df: pd.DataFrame, n: int = 20) -> pd.Series:
    """حجم الشمعة ÷ متوسط حجم آخر n شمعة سابقة (بدون الشمعة نفسها => لا تحيّز)."""
    base = df["volume"].shift(1).rolling(n, min_periods=max(5, n // 2)).mean()
    return df["volume"] / base.replace(0, np.nan)


def efficiency_ratio(close: pd.Series, n: int) -> float:
    """Kaufman ER: |صافي التغير| ÷ مجموع التغيرات. قريب من 1 = اتجاه نظيف، قريب من 0 = تذبذب."""
    c = close.iloc[-(n + 1):]
    if len(c) < n + 1:
        return float("nan")
    path = c.diff().abs().sum()
    return float(abs(c.iloc[-1] - c.iloc[0]) / path) if path > 0 else 0.0


# ----------------------------------------------------------------------
# خصائص الشمعة
# ----------------------------------------------------------------------
def candle_range(row) -> float:
    return float(row["high"] - row["low"])


def lower_wick_ratio(row) -> float:
    rng = candle_range(row)
    if rng <= 0:
        return 0.0
    return float((min(row["open"], row["close"]) - row["low"]) / rng)


def close_position(row) -> float:
    """موضع الإغلاق داخل المدى: 0 = عند القاع، 1 = عند القمة."""
    rng = candle_range(row)
    if rng <= 0:
        return 0.5
    return float((row["close"] - row["low"]) / rng)


def is_bullish(row) -> bool:
    return bool(row["close"] > row["open"])


def finite(x) -> bool:
    return x is not None and isinstance(x, (int, float, np.floating)) and math.isfinite(float(x))


def last_value(s: pd.Series):
    if s is None or len(s) == 0:
        return None
    v = s.iloc[-1]
    return float(v) if finite(v) else None


# ----------------------------------------------------------------------
# قمم/قيعان (Pivots) -- مؤكَّدة فقط (تحتاج right شموع بعدها => لا Look-ahead)
# ----------------------------------------------------------------------
def swing_lows(df: pd.DataFrame, left: int, right: int) -> list[int]:
    """قيعان مؤكدة (تحتاج right شموع بعدها => لا Look-ahead) -- تفويض لـindicators.find_swing_lows (نفس تعريف SMC)."""
    return _find_swing_lows(df, lookback=len(df), left=left, right=right)


def swing_highs(df: pd.DataFrame, left: int, right: int) -> list[int]:
    """قمم مؤكدة -- تفويض لـindicators.find_swing_highs."""
    return _find_swing_highs(df, lookback=len(df), left=left, right=right)


def count_touches(values: Iterable[float], level: float, tol: float, min_sep: int = 3) -> int:
    """عدد اللمسات المنفصلة (بينها min_sep شموع على الأقل) لمستوى ضمن ±tol."""
    n, last = 0, -10**9
    for i, v in enumerate(values):
        if abs(float(v) - level) <= tol and i - last >= min_sep:
            n += 1
            last = i
    return n


def relative_strength(coin_1h: pd.DataFrame, btc_1h: pd.DataFrame) -> dict:
    """
    الأداء النسبي للعملة مقابل BTC بنقاط مئوية على 1H و4H و24H (من شموع 1H مغلقة ومحاذاة بالزمن).
    القيمة الموجبة = العملة أقوى من BTC.
    """
    if coin_1h is None or btc_1h is None:
        return {"rs_1h": None, "rs_4h": None, "rs_24h": None}
    j = pd.concat([coin_1h["close"].rename("c"), btc_1h["close"].rename("b")], axis=1, join="inner").dropna()
    out = {}
    for name, bars in (("rs_1h", 1), ("rs_4h", 4), ("rs_24h", 24)):
        if len(j) <= bars:
            out[name] = None
            continue
        c = j["c"].iloc[-1] / j["c"].iloc[-1 - bars] - 1.0
        b = j["b"].iloc[-1] / j["b"].iloc[-1 - bars] - 1.0
        out[name] = float((c - b) * 100.0)
    return out
