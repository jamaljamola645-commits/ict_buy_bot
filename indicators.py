"""
indicators.py
==============
دوال المؤشرات الأساسية المستخدمة عبر كل مراحل الاستراتيجية.
جميع الدوال pure functions تعمل على pandas DataFrame/Series بأعمدة:
open, high, low, close, volume
"""

from __future__ import annotations
import numpy as np
import pandas as pd


def ema(series: pd.Series, period: int) -> pd.Series:
    """Exponential Moving Average."""
    return series.ewm(span=period, adjust=False).mean()


def rsi(series: pd.Series, period: int = 14) -> pd.Series:
    """Relative Strength Index (Wilder smoothing)."""
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    result = 100 - (100 / (1 + rs))
    # عندما avg_loss = 0 نظريًا RSI = 100 (اتجاه صاعد خالص)
    result = result.where(avg_loss != 0, 100.0)
    return result


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Average True Range (Wilder smoothing)."""
    high, low, close = df["high"], df["low"], df["close"]
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()


def rolling_percentile(series: pd.Series, window: int) -> float:
    """
    نسبة القيم الأقل من القيمة الحالية (آخر قيمة في السلسلة) ضمن نافذة
    trailing من طول window. تُرجع قيمة 0-100.
    """
    if len(series) == 0:
        return float("nan")
    window = min(window, len(series))
    window_data = series.iloc[-window:].dropna()
    if len(window_data) == 0:
        return float("nan")
    current = series.iloc[-1]
    if pd.isna(current):
        return float("nan")
    return float((window_data < current).mean() * 100)


def adaptive_rvol(
    df: pd.DataFrame, lookback_days: int = 20, bar_minutes: int = 15
) -> pd.Series:
    """
    Adaptive RVOL: حجم الشمعة الحالية مقارنة بمتوسط (median) حجم نفس
    "time-of-day bucket" خلال آخر lookback_days يوم، بدل RVOL ثابت طوال اليوم.
    """
    bars_per_day = max(1, int(round(24 * 60 / bar_minutes)))
    vol = df["volume"].to_numpy(dtype=float)
    n = len(vol)
    out = np.full(n, np.nan)

    for i in range(n):
        bucket_idxs = list(range(i % bars_per_day, i, bars_per_day))
        recent_bucket_idxs = bucket_idxs[-lookback_days:]
        if len(recent_bucket_idxs) < 3:
            continue
        baseline = np.median(vol[recent_bucket_idxs])
        if baseline > 0:
            out[i] = vol[i] / baseline

    return pd.Series(out, index=df.index, name="adaptive_rvol")


def find_swing_lows(
    df: pd.DataFrame, lookback: int = 30, left: int = 2, right: int = 2
) -> list[int]:
    """
    مواقع (indices) الـSwing Lows "المؤكدة" (confirmed) ضمن آخر lookback شمعة.
    "مؤكدة" تعني وجود right شموع لاحقة أعلى منها -> يوجد تأخير طبيعي بمقدار right شموع.
    """
    lows = df["low"]
    n = len(df)
    result = []
    start = max(left, n - lookback)
    end = n - right
    for i in range(start, end):
        window = lows.iloc[i - left : i + right + 1]
        val = lows.iloc[i]
        if val == window.min() and (window == val).sum() == 1:
            result.append(i)
    return result

def find_significant_swing_lows(
    df: pd.DataFrame,
    atr_series: pd.Series,
    lookback: int = 30,
    left: int = 2,
    right: int = 2,
    min_prominence_atr: float = 0.3,
    prominence_window: int = 10,
) -> list[int]:
    """
    مثل find_swing_lows لكن بفلتر بروز إضافي: يُشترط أن يكون القاع أدنى
    بمقدار min_prominence_atr × ATR على الأقل من أقرب قمة محلية (±prominence_window
    شمعة)، لاستبعاد التذبذبات الصغيرة داخل اتجاه نشط. كما تسمح بحالات Equal Lows
    (بخلاف find_swing_lows التي تستبعدها بشرط التفرّد الصارم).
    """
    lows = df["low"]
    highs = df["high"]
    n = len(df)
    start = max(left, n - lookback)
    end = n - right

    result = []
    for i in range(start, end):
        window = lows.iloc[i - left : i + right + 1]
        val = lows.iloc[i]
        # نسمح بالتعادل: val يجب أن يكون الأدنى (أو مساويًا للأدنى) في نافذته
        if val > window.min():
            continue

        atr_val = float(atr_series.iloc[i]) if pd.notna(atr_series.iloc[i]) else None
        if not atr_val or atr_val <= 0:
            continue

        w_start = max(0, i - prominence_window)
        w_end = min(n, i + prominence_window)
        local_high = highs.iloc[w_start:w_end].max()
        prominence_atr = (local_high - val) / atr_val

        if prominence_atr >= min_prominence_atr:
            result.append(i)

    return result
    
def find_swing_highs(
    df: pd.DataFrame, lookback: int = 30, left: int = 2, right: int = 2
) -> list[int]:
    """مواقع الـSwing Highs المؤكدة ضمن آخر lookback شمعة."""
    highs = df["high"]
    n = len(df)
    result = []
    start = max(left, n - lookback)
    end = n - right
    for i in range(start, end):
        window = highs.iloc[i - left : i + right + 1]
        val = highs.iloc[i]
        if val == window.max() and (window == val).sum() == 1:
            result.append(i)
    return result

def find_significant_swing_highs(
    df: pd.DataFrame, atr_series: pd.Series,
    lookback: int = 30, left: int = 2, right: int = 2,
    min_prominence_atr: float = 0.3, prominence_window: int = 10,
) -> list[int]:
    """مطابقة لـfind_significant_swing_lows لكن للقمم -- بروز كافٍ عن أقرب قاع محلي بمعيار ATR."""
    highs, lows = df["high"], df["low"]
    n = len(df)
    start, end = max(left, n - lookback), n - right
    result = []
    for i in range(start, end):
        window = highs.iloc[i - left : i + right + 1]
        val = highs.iloc[i]
        if val < window.max():
            continue
        atr_val = float(atr_series.iloc[i]) if pd.notna(atr_series.iloc[i]) else None
        if not atr_val or atr_val <= 0:
            continue
        w_start, w_end = max(0, i - prominence_window), min(n, i + prominence_window)
        local_low = lows.iloc[w_start:w_end].min()
        if (val - local_low) / atr_val >= min_prominence_atr:
            result.append(i)
    return result
 
