"""
بيانات اصطناعية حتمية (seeded) لاختبار المحرك. ليست بيانات سوق حقيقية ولا تدخل مسار التشغيل.
"""
import sys
import types

import numpy as np
import pandas as pd

if "dotenv" not in sys.modules:   # config.py يستورد dotenv؛ غير متاح في بيئة الاختبار
    try:
        import dotenv  # noqa: F401
    except ImportError:
        sys.modules["dotenv"] = types.SimpleNamespace(load_dotenv=lambda *a, **k: None)

from config import BuyConfig  # noqa: E402
from buy_strategy.models import SymbolData, MarketState, BEARISH, RANGE, BULLISH, RECOVERY, CRASH  # noqa: E402

END_1H = pd.Timestamp("2026-11-19 12:00", tz="UTC")     # فتح آخر شمعة 1H مغلقة (تُغلق 13:00)
END_15M = pd.Timestamp("2026-11-19 13:30", tz="UTC")    # فتح آخر شمعة 15M مغلقة (تُغلق 13:45)
NOW = pd.Timestamp("2026-11-19 13:50", tz="UTC")
COLS = ["open", "high", "low", "close", "volume"]


def index(n, end, minutes):
    return pd.date_range(end=end, periods=n, freq=f"{minutes}min")


def frame(rows, end, minutes):
    return pd.DataFrame(rows, columns=COLS, index=index(len(rows), end, minutes), dtype=float)


def noise_rows(closes, rng, wick=0.25, vol=1000.0, vol_noise=0.15):
    """يبني شموعًا من سلسلة إغلاقات: open = إغلاق سابق، وذيول عشوائية صغيرة."""
    rows, prev = [], closes[0]
    for c in closes:
        o = prev
        hi = max(o, c) + abs(rng.normal(0, wick))
        lo = min(o, c) - abs(rng.normal(0, wick))
        rows.append((o, hi, lo, c, vol * (1 + rng.normal(0, vol_noise))))
        prev = c
    return rows


def regime(name, **kw):
    allowed = BuyConfig.ALLOWED_BY_REGIME[name]
    return MarketState(regime=name, allowed=allowed, btc_crash_active=(name == CRASH),
                       btc_stabilizing=kw.get("btc_stabilizing", True), breadth_pct=kw.get("breadth_pct", 50.0))


def btc_flat(n=150, price=60000.0, seed=1):
    rng = np.random.default_rng(seed)
    closes = price + np.cumsum(rng.normal(0, price * 0.0006, n))
    return frame(noise_rows(closes, rng, wick=price * 0.0004, vol=500), END_1H, 60)


def df4h_flat(price=100.0, n=100, seed=2, low_floor=None):
    rng = np.random.default_rng(seed)
    closes = price + np.cumsum(rng.normal(0, 0.3, n))
    rows = noise_rows(closes, rng, wick=0.4, vol=4000)
    if low_floor is not None:
        rows = [(o, h, max(l, low_floor), c, v) for o, h, l, c, v in rows]
    return frame(rows, END_1H, 240)


# ----------------------------------------------------------------------
# 1) Capitulation
# ----------------------------------------------------------------------
def capitulation_data(final_close=96.2, climax_vol=6000.0, lower_low_after=False):
    rng = np.random.default_rng(10)
    # 1H: 120 شمعة أولى هادئة حول 102-104 (مدى سابق؛ قيعانه ~101.5)، ثم هبوط تدريجي ثم ذروة بيع
    closes = list(103 + np.cumsum(rng.normal(0, 0.12, 120)))
    closes = [min(max(c, 102.2), 104.5) for c in closes]
    rows = noise_rows(closes, rng, wick=0.15, vol=1000)
    rows = [(o, h, max(l, 101.5), c, v) for o, h, l, c, v in rows]
    # 120..142: هبوط تدريجي 103 -> 96.5
    prev = rows[-1][3]
    for i, c in enumerate(np.linspace(prev, 96.5, 23)):
        o = prev
        rows.append((o, max(o, c) + 0.55, min(o, c) - 0.55, c, 1300.0))
        prev = c
    # 143..145: تسارع، 146 = شمعة الذروة (k) بذيل سفلي طويل وحجم ضخم
    rows.append((96.5, 96.6, 95.3, 95.5, 2200.0))   # 143
    rows.append((95.5, 95.6, 94.5, 94.7, 2800.0))   # 144
    rows.append((94.7, 94.8, 93.9, 94.0, 3200.0))   # 145
    rows.append((94.9, 95.5, 93.5, 95.2, climax_vol))   # 146  (low=93.5، ذيل سفلي ~0.7 من المدى)
    rows.append((95.2, 95.9, 94.9, 95.6, 1500.0))   # 147
    rows.append((95.6, 96.1, 95.3, 95.8, 1200.0))   # 148
    rows.append((95.8, 96.3, 95.5, 96.0, 1100.0))   # 149
    h1 = frame(rows, END_1H, 60)

    # 15M: تاريخ هادئ ثم ذيل مصمَّم يغطي من فتح شمعة الذروة (09:00) حتى 13:30
    hist_n = 200 - 19
    rng2 = np.random.default_rng(11)
    hist_closes = list(100 + np.cumsum(rng2.normal(0, 0.05, hist_n)))
    hist = noise_rows(hist_closes, rng2, wick=0.08, vol=700)
    tail = [
        (96.0, 96.1, 95.0, 95.2, 2500), (95.2, 95.3, 94.2, 94.4, 3000),
        (94.4, 94.5, 93.5 if not lower_low_after else 93.5, 93.9, 4000), (93.9, 95.3, 93.8, 95.0, 3500),   # 09:00-09:45
        (95.0, 95.4, 94.9, 95.2, 800), (95.2, 95.3, 94.9, 95.1, 800), (95.1, 95.5, 95.0, 95.4, 800), (95.4, 95.5, 95.1, 95.3, 800),
        (95.3, 95.7, 95.2, 95.6, 800), (95.6, 95.7, 95.3, 95.5, 800), (95.5, 95.9, 95.4, 95.7, 800), (95.7, 95.8, 95.5, 95.6, 800),
        (95.6, 96.0, 95.5, 95.9, 800), (95.9, 96.0, 95.7, 95.8, 800), (95.8, 96.1, 95.7, 96.0, 800), (96.0, 96.1, 95.8, 95.9, 800),   # 10:00-12:45
        (95.9, 96.0, 95.6, 95.7, 800), (95.7, 96.0, 95.5, 95.9, 800),                                                                # 13:00, 13:15
        (95.9, final_close + 0.15, 95.8, final_close, 1800),                                                                          # 13:30 (التأكيد)
    ]
    if lower_low_after:
        tail[8] = (95.3, 95.7, 92.9, 95.6, 800)   # قاع أدنى بعد الذروة
    m15 = frame(hist + tail, END_15M, 15)
    df4h = df4h_flat(100.0, low_floor=97.5)
    df4h.iloc[-30, df4h.columns.get_loc("low")] = 93.6       # دعم حقيقي سابق قرب قاع الذروة (93.5)
    return SymbolData(symbol="TEST/USDT", df15=m15, df1h=h1, df4h=df4h, btc_1h=btc_flat())


# ----------------------------------------------------------------------
# 2) Relief rally (سوق هابط)
# ----------------------------------------------------------------------
def relief_data(vol_last=2200.0):
    rng = np.random.default_rng(20)
    closes = list(np.linspace(120, 99.5, 126))               # هبوط طويل
    rows = noise_rows(closes, rng, wick=0.5, vol=1000)
    # 126..139 تذبذب هابط ببطء ثم القاع عند 140
    prev = closes[-1]
    for c in [99.2, 98.9, 99.0, 98.7, 98.6, 98.3, 98.0, 98.1, 97.8, 97.6, 97.5, 97.3, 97.2, 97.0]:
        rows.append((prev, max(prev, c) + 0.25, min(prev, c) - 0.25, c, 1000.0))
        prev = c
    # 140: قاع بذيل سفلي واضح
    rows.append((prev, prev + 0.2, 95.6, 96.8, 1800.0))     # low=95.6
    for c in [97.0, 97.3, 97.5, 97.7, 97.9, 98.0, 98.1, 98.2, 98.3]:   # 141..149 ارتفاع تدريجي (قيعان أعلى)
        rows.append((rows[-1][3], c + 0.6, rows[-1][3] - 0.45, c, 1100.0))
    h1 = frame(rows, END_1H, 60)

    hist_n = 200 - 20
    rng2 = np.random.default_rng(21)
    hist_closes = list(97.8 + np.cumsum(rng2.normal(0, 0.05, hist_n)))
    hist = noise_rows(hist_closes, rng2, wick=0.08, vol=700)
    tail = []
    p = 97.9
    for i in range(19):
        c = p + (0.03 if i % 2 == 0 else -0.01)
        tail.append((p, max(p, c) + 0.05, min(p, c) - 0.05, c, 700.0))
        p = c
    tail.append((p, p + 0.5, p - 0.02, p + 0.45, vol_last))   # شمعة 13:30: اختراق قمة محلية بحجم
    m15 = frame(hist + tail, END_15M, 15)
    return SymbolData(symbol="TEST/USDT", df15=m15, df1h=h1, df4h=df4h_flat(105.0), btc_1h=btc_flat())


# ----------------------------------------------------------------------
# 3) Relative strength breakout
# ----------------------------------------------------------------------
def rs_data(coin_flat=False):
    rng = np.random.default_rng(30)
    # قاعدة 1H: 100 شمعة تتأرجح بين 100 و102، قممها تلمس 102 عدة مرات
    base = []
    for i in range(100):
        ph = np.sin(i / 3.0)
        c = 101.0 + 0.8 * ph
        base.append((c - 0.1, 102.0 if ph > 0.85 else c + 0.3, c - 0.4, c, 1000.0 + rng.normal(0, 80)))
    # 100..146: تماسك ثم صعود قوي نسبيًا (يمنح قوة 24H)
    rows = list(base)
    prev = rows[-1][3]
    seq = [100.8 + 0.02 * i for i in range(45)]            # تماسك قرب 101-101.7
    for c in seq:
        rows.append((prev, min(max(prev, c) + 0.25, 101.95), min(prev, c) - 0.25, c, 1000.0))
        prev = c
    # 145: شمعة الاختراق؟ نضع الاختراق عند 147
    rows.append((101.4, 101.9, 101.3, 101.8, 1000.0))      # 145
    rows.append((101.8, 103.0, 101.7, 102.7, 3500.0))      # 146 اختراق بإغلاق > 102
    rows.append((102.7, 102.9, 101.95, 102.4, 1500.0))     # 147 إعادة اختبار قرب 102
    rows.append((102.4, 102.8, 102.3, 102.6, 1300.0))      # 148
    rows.append((102.6, 102.9, 102.4, 102.55, 1300.0))     # 149
    h1 = frame(rows, END_1H, 60)
    btc = btc_flat(len(rows))
    if coin_flat:   # عملة ضعيفة مقابل BTC: نمنع القوة النسبية
        h1["close"] = h1["close"] * 0 + 100.0
        h1["open"] = h1["close"]; h1["high"] = h1["close"] + 0.3; h1["low"] = h1["close"] - 0.3

    rng2 = np.random.default_rng(31)
    hist = noise_rows(list(102.4 + np.cumsum(rng2.normal(0, 0.03, 197))), rng2, wick=0.06, vol=700)
    tail = [(102.5, 102.6, 102.4, 102.45, 700), (102.45, 102.5, 102.35, 102.4, 700), (102.4, 102.6, 102.38, 102.57, 1200)]
    m15 = frame(hist + tail, END_15M, 15)
    return SymbolData(symbol="TEST/USDT", df15=m15, df1h=h1, df4h=df4h_flat(102.5), btc_1h=btc)


# ----------------------------------------------------------------------
# 4) Range rebound
# ----------------------------------------------------------------------
def range_data():
    rng = np.random.default_rng(40)
    n = 150
    closes = [100.0 + 3.0 * np.sin(2 * np.pi * (i - 5) / 24.0) for i in range(n)]
    rows = []
    prev = closes[0]
    for c in closes:
        o = prev
        hi = max(o, c) + 0.15
        lo = min(o, c) - 0.15
        rows.append((o, hi, lo, c, 1000.0 + rng.normal(0, 60)))
        prev = c
    # القمم/القيعان: نثبّت قيم متطابقة تقريبًا لتأكيد اللمسات
    rows = [(o, min(h, 103.4), max(l, 96.6), c, v) for o, h, l, c, v in rows]
    h1 = frame(rows, END_1H, 60)
    # آخر 15M: قرب أدنى النطاق مع اختراق ذيل ثم استعادة
    rng2 = np.random.default_rng(41)
    hist = noise_rows(list(98.0 + np.cumsum(rng2.normal(0, 0.03, 190))), rng2, wick=0.06, vol=700)
    tail = [
        (97.9, 97.95, 97.5, 97.6, 700), (97.6, 97.7, 97.2, 97.3, 800), (97.3, 97.4, 96.4, 96.6, 1100),   # كسر ذيل تحت 96.6
        (96.6, 97.2, 96.5, 97.1, 1500), (97.1, 97.4, 97.0, 97.35, 1300),
        (97.35, 97.45, 97.2, 97.25, 900), (97.25, 97.3, 97.1, 97.15, 800), (97.15, 97.6, 97.1, 97.55, 1600),
        (97.6, 97.65, 97.3, 97.35, 900), (97.35, 97.4, 96.4, 96.9, 1500),
        (96.9, 97.0, 96.7, 96.95, 1100), (96.95, 97.6, 96.9, 97.5, 1700),
    ]
    m15 = frame(hist + tail, END_15M, 15)
    return SymbolData(symbol="TEST/USDT", df15=m15, df1h=h1, df4h=df4h_flat(100.0), btc_1h=btc_flat(n))


# ----------------------------------------------------------------------
# BTC لاختبار تصنيف السوق
# ----------------------------------------------------------------------
def btc_frames(kind, seed=50):
    rng = np.random.default_rng(seed)
    n1, n4 = 150, 100
    price = 60000.0
    if kind == "bull":
        c1 = price * np.cumprod(1 + 0.0015 + rng.normal(0, 0.0004, n1))
        c4 = price * np.cumprod(1 + 0.006 + rng.normal(0, 0.0015, n4))
    elif kind == "bear":
        c1 = price * np.cumprod(1 - 0.0015 + rng.normal(0, 0.0004, n1))
        c4 = price * np.cumprod(1 - 0.006 + rng.normal(0, 0.0015, n4))
    elif kind in ("crash", "recovery"):
        c1 = price * np.cumprod(1 + rng.normal(0, 0.0004, n1))
        c4 = price * np.cumprod(1 + rng.normal(0, 0.001, n4))
        if kind == "crash":
            for i, r in zip(range(n1 - 4, n1), (-0.012, -0.015, -0.014, -0.012)):
                c1[i:] = c1[i:] * (1 + r)
        else:   # انهيار قبل ~10 ساعات ثم قاع مستقر وارتداد
            for i, r in zip(range(n1 - 14, n1 - 10), (-0.012, -0.015, -0.014, -0.012)):
                c1[i:] = c1[i:] * (1 + r)
            for i, r in zip(range(n1 - 7, n1), (0.002, 0.004, 0.003, 0.005, 0.004, 0.003, 0.004)):
                c1[i:] = c1[i:] * (1 + r)
    else:   # range
        c1 = price * (1 + 0.004 * np.sin(np.arange(n1) / 4.0) + rng.normal(0, 0.0003, n1))
        c4 = price * (1 + 0.004 * np.sin(np.arange(n4) / 3.0) + rng.normal(0, 0.0005, n4))

    def mk(c, end, minutes, wick):
        rows, prev = [], c[0]
        for x in c:
            rows.append((prev, max(prev, x) * (1 + wick), min(prev, x) * (1 - wick), x, 1000.0))
            prev = x
        return frame(rows, end, minutes)

    h1, h4 = mk(c1, END_1H, 60, 0.0004), mk(c4, END_1H, 240, 0.0008)
    if kind == "crash":   # شموع الهبوط الأخيرة: مدى كبير وحجم عالٍ
        h1.iloc[-4:, h1.columns.get_loc("volume")] = 5000.0
    return h1, h4
