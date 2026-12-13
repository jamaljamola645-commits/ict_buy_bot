"""
key_levels.py
=============
المرحلة 1: المستويات الرئيسية (قمم/قيعان/دعوم/مقاومات) من الفريمات الكبيرة.

المستويات المبنية لكل رمز (UTC):
  - ATH / ATL : القمة/القاع التاريخي على Binance (من الشموع الشهرية الكاملة)
  - PMH / PML : قمة/قاع الشهر السابق (المغلق)
  - PWH / PWL : قمة/قاع الأسبوع السابق (المغلق)
  - PDH / PDL : قمة/قاع اليوم السابق (المغلق)
  - D_* / W_* : قمم/قيعان محورية (Pivots) يومية وأسبوعية، تُدمج المتقاربة منها،
                وتُسمّى SUP/RES إن لُمست مرتين فأكثر، وإلا HIGH/LOW.

الاستخدامات:
  1) KeyLevelsCache      : بناء/تخزين المستويات مؤقتًا (بميزانية طلبات لكل دورة).
  2) zone_level_context  : هل منطقة الدخول قريبة من قاع/دعم مهم؟ (للتسجيل + رسالة الإشارة)
  3) levels_reached      : هل وصل السعر إلى مستوى؟
  4) run_level_alerts    : تنبيهات وصول السعر لقمة/قاع تاريخي أو أسبوعي/شهري.
  5) iter_key_level_sweeps : (المرحلة 2) Sweep لقاع رئيسي من الفريمات الكبيرة + استعادة.
  6) historical_low_status : (المرحلة 2) هل يشكّل الـSweep قاعًا تاريخيًا؟

كل المعاملات تُقرأ من Config عبر getattr بقيم افتراضية، فلا يتعطل الملف إن نقص مفتاح.
"""

from __future__ import annotations
import logging
import time
from collections import deque

import numpy as np
import pandas as pd

from config import Config
from exchange_client import ExchangeBackoffError

log = logging.getLogger("ICT-Buy-Bot.key_levels")

LABEL_AR = {
    "ATH": "قمة تاريخية", "ATL": "قاع تاريخي",
    "PMH": "قمة الشهر السابق", "PML": "قاع الشهر السابق",
    "PWH": "قمة الأسبوع السابق", "PWL": "قاع الأسبوع السابق",
    "PDH": "قمة اليوم السابق", "PDL": "قاع اليوم السابق",
    "W_RES": "مقاومة أسبوعية", "W_SUP": "دعم أسبوعي",
    "W_HIGH": "قمة أسبوعية سابقة", "W_LOW": "قاع أسبوعي سابق",
    "D_RES": "مقاومة يومية", "D_SUP": "دعم يومي",
    "D_HIGH": "قمة يومية سابقة", "D_LOW": "قاع يومي سابق",
}
TF_AR = {"all": "تاريخي", "1m": "شهري", "1w": "أسبوعي", "1d": "يومي"}
REL_AR = {
    "inside_zone": "داخل منطقة الدخول",
    "swept": "سحبه الـSweep ثم ارتد السعر",
    "held_above": "توقف السعر فوقه مباشرة",
}


def _cfg(name: str, default):
    return getattr(Config, name, default)


def _fmt(p: float) -> str:
    return f"{p:.8g}"


# ----------------------------------------------------------------------
# أدوات داخلية
# ----------------------------------------------------------------------
def _utc_now() -> pd.Timestamp:
    return pd.Timestamp.now(tz="UTC").tz_localize(None)


def _closed_only(df, tf: str, now: pd.Timestamp):
    """يستبعد الشمعة الجارية (غير المغلقة). الشهري يُقارن بالتقويم لأن طول الشهر متغيّر."""
    if df is None or len(df) == 0:
        return df
    last_open = df.index[-1]
    if tf == "1d":
        closed = last_open + pd.Timedelta(days=1) <= now
    elif tf == "1w":
        closed = last_open + pd.Timedelta(days=7) <= now
    else:  # "1m"
        closed = last_open.to_period("M") < now.to_period("M")
    return df if closed else df.iloc[:-1]


def _lv(price, kind: str, label: str, tf: str, weight: int, touches: int = 1) -> dict:
    return {
        "price": float(price), "kind": kind, "label": label,
        "tf": tf, "weight": int(weight), "touches": int(touches),
    }


def _pivots(df, left: int, right: int):
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    n = len(df)
    hs, ls = [], []
    last_h = last_l = -10**9
    for i in range(left, n - right):
        if highs[i] >= highs[i - left: i + right + 1].max() and i - last_h > right:
            hs.append(float(highs[i]))
            last_h = i
        if lows[i] <= lows[i - left: i + right + 1].min() and i - last_l > right:
            ls.append(float(lows[i]))
            last_l = i
    return hs, ls


def _cluster(prices: list[float], tol: float) -> list[tuple[float, int]]:
    """يدمج الأسعار المتقاربة (نسبة tol) -> [(متوسط السعر، عدد اللمسات)]."""
    clusters: list[list[float]] = []
    for p in sorted(prices):
        if clusters and abs(p - np.mean(clusters[-1])) / p <= tol:
            clusters[-1].append(p)
        else:
            clusters.append([p])
    return [(float(np.mean(c)), len(c)) for c in clusters]


def _dedupe(levels: list[dict], tol: float) -> list[dict]:
    """دمج المستويات المتقاربة من نفس النوع (يبقى الأعلى وزنًا، وتُسجَّل البقية في also)."""
    kept: list[dict] = []
    for lv in sorted(levels, key=lambda x: (-x["weight"], x["price"])):
        for k in kept:
            if k["kind"] == lv["kind"] and abs(k["price"] - lv["price"]) / k["price"] <= tol:
                k["touches"] += lv.get("touches", 1)
                k.setdefault("also", []).append(lv["label"])
                break
        else:
            kept.append(lv)
    return sorted(kept, key=lambda x: x["price"])


# ----------------------------------------------------------------------
# 1) بناء المستويات
# ----------------------------------------------------------------------
def build_levels(df_1d, df_1w, df_1m, now: pd.Timestamp | None = None) -> list[dict]:
    """
    df_1d/df_1w/df_1m: شموع خام تشمل الشمعة الجارية (exchange.fetch_ohlcv_raw_df).
    تُرجع قائمة مستويات (dicts قابلة للتسجيل في JSON).
    """
    now = now or _utc_now()
    tol = _cfg("KEY_LEVELS_CLUSTER_TOL_PCT", 0.40) / 100.0
    min_touch = _cfg("KEY_LEVELS_MIN_TOUCHES_SR", 2)

    d = _closed_only(df_1d, "1d", now)
    w = _closed_only(df_1w, "1w", now)
    m = _closed_only(df_1m, "1m", now)

    raw: list[dict] = []

    # قمم/قيعان الفترة السابقة المغلقة
    for df, hi_lbl, lo_lbl, tf, wt in (
        (d, "PDH", "PDL", "1d", 2),
        (w, "PWH", "PWL", "1w", 4),
        (m, "PMH", "PML", "1m", 5),
    ):
        if df is not None and len(df):
            last = df.iloc[-1]
            raw.append(_lv(last["high"], "high", hi_lbl, tf, wt))
            raw.append(_lv(last["low"], "low", lo_lbl, tf, wt))

    # القمة/القاع التاريخي (يشمل الشهر الجاري)، بشرط تاريخ كافٍ
    if df_1m is not None and len(df_1m) >= _cfg("ATH_ATL_MIN_MONTHS", 6):
        raw.append(_lv(df_1m["high"].max(), "high", "ATH", "all", 6))
        raw.append(_lv(df_1m["low"].min(), "low", "ATL", "all", 6))

    # القمم/القيعان المحورية اليومية والأسبوعية
    for df, tf, pfx, base, (left, right) in (
        (d, "1d", "D", 2, _cfg("KEY_LEVELS_PIVOT_1D", (3, 3))),
        (w, "1w", "W", 3, _cfg("KEY_LEVELS_PIVOT_1W", (2, 2))),
    ):
        if df is None or len(df) < left + right + 1:
            continue
        hs, ls = _pivots(df, left, right)
        for price, n in _cluster(hs, tol):
            sr = n >= min_touch
            raw.append(_lv(price, "high", f"{pfx}_RES" if sr else f"{pfx}_HIGH", tf, base + (1 if sr else 0), n))
        for price, n in _cluster(ls, tol):
            sr = n >= min_touch
            raw.append(_lv(price, "low", f"{pfx}_SUP" if sr else f"{pfx}_LOW", tf, base + (1 if sr else 0), n))

    return _dedupe(raw, tol)


# ----------------------------------------------------------------------
# 2) وصول السعر إلى مستوى
# ----------------------------------------------------------------------
def levels_reached(levels, price: float, labels=None, band_pct=None, beyond_pct=None, ref_price=None) -> list[dict]:
    """
    مستوى "وُصل إليه" إذا كان السعر ضمن النطاق [-band, +band] حوله، أو تجاوزه بمسافة
    beyond (كسر/قمة أو قاع جديد). تُرجع [{"level":..,"label":..,"dist_pct":..}] مرتبة بالوزن.

    ref_price (اختياري): سعر مرجعي أقدم لتحديد اتجاه الاقتراب:
      - القمة تُحتسب فقط إن كان السعر صاعدًا نحوها: المرجع تحتها والسعر الآن أعلى منه
        بمقدار LEVEL_ALERT_MIN_MOVE_PCT على الأقل.
      - القاع تُحتسب فقط إن كان السعر هابطًا نحوه: المرجع فوقه والسعر الآن أدنى منه.
    بدون ref_price لا يُطبَّق شرط الاتجاه (السلوك القديم).
    """
    if not levels or not price:
        return []
    band = (band_pct if band_pct is not None else _cfg("LEVEL_ALERT_BAND_PCT", 0.50)) / 100.0
    beyond = (beyond_pct if beyond_pct is not None else _cfg("LEVEL_ALERT_BEYOND_PCT", 1.5)) / 100.0
    move = _cfg("LEVEL_ALERT_MIN_MOVE_PCT", 0.10) / 100.0
    out = []
    for lv in levels:
        names = [lv["label"], *lv.get("also", [])]
        if labels is not None:
            names = [n for n in names if n in labels]
            if not names:
                continue
        p = lv["price"]
        if lv["kind"] == "low":
            hit = p * (1 - beyond) <= price <= p * (1 + band)
            if hit and ref_price is not None:                      # القاع: يهبط السعر نحوه
                hit = ref_price > p and price <= ref_price * (1 - move)
        else:
            hit = p * (1 - band) <= price <= p * (1 + beyond)
            if hit and ref_price is not None:                      # القمة: يصعد السعر نحوها
                hit = ref_price < p and price >= ref_price * (1 + move)
        if hit:
            out.append({"level": lv, "label": names[0], "dist_pct": (price - p) / p * 100.0})
    out.sort(key=lambda x: (-x["level"]["weight"], abs(x["dist_pct"])))
    return out


# ----------------------------------------------------------------------
# 3) سياق منطقة الدخول (قرب قاع/دعم)
# ----------------------------------------------------------------------
def zone_level_context(levels, zone_low, zone_high, sweep_low, atr_val) -> dict:
    """
    هل توجد قيعان/دعوم مهمة ضمن النطاق [min(zone_low, sweep_low) - NEAR×ATR ... zone_high]؟
    relation: inside_zone | swept (سحبه الـSweep) | held_above (توقف السعر فوقه).
    """
    empty = {"near_support": False, "supports": [], "has_historical_low": False, "support_score": 0.0}
    if not levels or zone_low is None or zone_high is None or not atr_val or atr_val <= 0:
        return empty
    if sweep_low is None:
        sweep_low = zone_low

    near = _cfg("KEY_LEVEL_NEAR_ATR", 0.5) * atr_val
    win_low = min(zone_low, sweep_low) - near
    hits = []
    for lv in levels:
        if lv["kind"] != "low":
            continue
        p = lv["price"]
        if not (win_low <= p <= zone_high):
            continue
        if zone_low <= p <= zone_high:
            rel = "inside_zone"
        elif sweep_low < p < zone_low:
            rel = "swept"
        else:
            rel = "held_above"
        hits.append({
            "label": lv["label"], "tf": lv["tf"], "price": lv["price"],
            "weight": lv["weight"], "relation": rel, "also": lv.get("also", []),
        })
    if not hits:
        return empty

    hits.sort(key=lambda h: -h["weight"])
    all_labels = {h["label"] for h in hits} | {a for h in hits for a in h["also"]}
    score = min(1.0, hits[0]["weight"] / 6.0 + 0.1 * (len(hits) - 1))
    return {
        "near_support": True,
        "supports": hits,
        "has_historical_low": "ATL" in all_labels,
        "support_score": round(score, 3),
    }


def describe_context_ar(ctx: dict | None) -> str:
    """نص جاهز لرسالة الإشارة. فارغ إن لم تكن المنطقة قرب قاع/دعم."""
    if not ctx or not ctx.get("near_support"):
        return ""
    head = (
        "📍 منطقة الدخول قريبة من قاع تاريخي"
        if ctx.get("has_historical_low")
        else "📍 منطقة الدخول قريبة من قاع/دعم مهم"
    )
    lines = []
    for h in ctx["supports"][:2]:
        lines.append(
            f"   • {LABEL_AR.get(h['label'], h['label'])} ({TF_AR.get(h['tf'], h['tf'])}) "
            f"عند {_fmt(h['price'])} — {REL_AR[h['relation']]}"
        )
    return head + "\n" + "\n".join(lines)


# ----------------------------------------------------------------------
# 4) الكاش وبناء المستويات بميزانية طلبات
# ----------------------------------------------------------------------
class KeyLevelsCache:
    def __init__(self):
        self._data: dict[str, dict] = {}
        self._failed: dict[str, float] = {}
        self._price_hist: dict[str, deque] = {}     # symbol -> deque[(ts, price)] لتحديد اتجاه الاقتراب

    def record_price(self, symbol: str, price: float, now: float | None = None) -> None:
        now = now or time.time()
        dq = self._price_hist.setdefault(symbol, deque())
        dq.append((now, float(price)))
        horizon = _cfg("LEVEL_ALERT_DIRECTION_MINUTES", 30) * 60 * 2
        while dq and now - dq[0][0] > horizon:
            dq.popleft()

    def reference_price(self, symbol: str, now: float | None = None):
        """
        أقدم سعر ضمن نافذة LEVEL_ALERT_DIRECTION_MINUTES (مرجع قياس الاتجاه).
        None إن كان التاريخ أقصر من LEVEL_ALERT_MIN_HISTORY_MINUTES (مثلًا بعد إعادة التشغيل).
        """
        dq = self._price_hist.get(symbol)
        if not dq:
            return None
        now = now or time.time()
        window = _cfg("LEVEL_ALERT_DIRECTION_MINUTES", 30) * 60
        min_age = _cfg("LEVEL_ALERT_MIN_HISTORY_MINUTES", 10) * 60
        for ts, p in dq:                           # من الأقدم للأحدث
            if now - ts <= window:
                return p if (now - ts) >= min_age else None
        return None

    def get(self, symbol: str):
        e = self._data.get(symbol)
        return e["levels"] if e else None

    def _is_fresh(self, symbol: str, now: float) -> bool:
        e = self._data.get(symbol)
        if not e:
            return False
        ttl = _cfg("KEY_LEVELS_TTL_HOURS", 6) * 3600
        same_day = time.gmtime(e["built_at"]).tm_yday == time.gmtime(now).tm_yday \
            and time.gmtime(e["built_at"]).tm_year == time.gmtime(now).tm_year
        return same_day and (now - e["built_at"]) < ttl     # تغيّر اليوم UTC يُبطل مستويات اليوم/الأسبوع/الشهر السابق

    def _recently_failed(self, symbol: str, now: float) -> bool:
        t = self._failed.get(symbol)
        return t is not None and (now - t) < 30 * 60

    def _build(self, exchange, symbol: str) -> bool:
        try:
            df_1d = exchange.fetch_ohlcv_raw_df(symbol, "1d", limit=_cfg("KEY_LEVELS_1D_CANDLES", 200))
            df_1w = exchange.fetch_ohlcv_raw_df(symbol, "1w", limit=_cfg("KEY_LEVELS_1W_CANDLES", 200))
            df_1m = exchange.fetch_ohlcv_raw_df(symbol, "1M", limit=_cfg("KEY_LEVELS_1M_CANDLES", 1000))
            levels = build_levels(df_1d, df_1w, df_1m)
        except ExchangeBackoffError:
            raise
        except Exception as e:
            self._failed[symbol] = time.time()
            log.debug(f"{symbol}: فشل بناء المستويات ({e})")
            return False
        self._data[symbol] = {"levels": levels, "built_at": time.time()}
        self._failed.pop(symbol, None)
        return True

    def ensure(self, exchange, symbol: str):
        """يُرجع المستويات (يبنيها فورًا إن كانت غير موجودة/قديمة). لا يرمي إلا ExchangeBackoffError."""
        now = time.time()
        if not self._is_fresh(symbol, now) and not self._recently_failed(symbol, now):
            self._build(exchange, symbol)
        return self.get(symbol)

    def refresh_budgeted(self, exchange, symbols, max_per_cycle: int | None = None) -> int:
        """يحدّث عددًا محدودًا من الرموز كل دورة (الأقدم/غير المبني أولًا) لتجنب موجات الطلبات."""
        if not _cfg("KEY_LEVELS_ENABLED", True):
            return 0
        budget = max_per_cycle or _cfg("KEY_LEVELS_REFRESH_PER_CYCLE", 6)
        now = time.time()
        due = [s for s in symbols if not self._is_fresh(s, now) and not self._recently_failed(s, now)]
        due.sort(key=lambda s: self._data.get(s, {}).get("built_at", 0.0))
        built = 0
        for s in due[:budget]:
            if self._build(exchange, s):
                built += 1
        return built


# ----------------------------------------------------------------------
# 5) تنبيهات وصول السعر لقمم/قيعان تاريخية وأسبوعية وشهرية
# ----------------------------------------------------------------------
def format_level_alert_ar(symbol: str, label: str, lv: dict, price: float, dist_pct: float) -> str:
    emoji = "🔻" if lv["kind"] == "low" else "🔺"
    star = "⭐ " if label in ("ATH", "ATL") else ""
    how = "هابطًا" if lv["kind"] == "low" else "صاعدًا"
    return (
        f"{emoji} {star}{symbol}: السعر وصل {how} إلى {LABEL_AR.get(label, label)}\n"
        f"المستوى: {_fmt(lv['price'])} | السعر الآن: {_fmt(price)} ({dist_pct:+.2f}%)\n"
        f"الإطار: {TF_AR.get(lv['tf'], lv['tf'])}"
    )


def run_level_alerts(exchange, state, notifier, universe, cache: KeyLevelsCache) -> int:
    """
    يمرّ على الرموز، ويرسل (إلى قروب المتابعة) تنبيهًا عند وصول السعر لمستوى ضمن
    LEVEL_ALERT_LABELS. تنبيه واحد لكل مستوى كل LEVEL_ALERT_COOLDOWN_HOURS،
    وبحد أقصى LEVEL_ALERTS_MAX_PER_CYCLE في الدورة (الأعلى وزنًا أولًا).
    الاتجاه (LEVEL_ALERT_DIRECTIONAL): القمة يُنبَّه لها عند اقتراب السعر صاعدًا، والقاع عند
    اقترابه هابطًا (مقارنةً بسعر قبل ~LEVEL_ALERT_DIRECTION_MINUTES دقيقة).
    يعتمد على آخر أسعار مخزَّنة من get_usdt_spot_universe (بلا أي طلب شبكة إضافي).
    """
    if not _cfg("KEY_LEVELS_ENABLED", True):
        return 0
    labels = _cfg("LEVEL_ALERT_LABELS", {"ATH", "ATL", "PWH", "PWL", "PMH", "PML"})
    cooldown_min = int(_cfg("LEVEL_ALERT_COOLDOWN_HOURS", 12) * 60)
    max_per_cycle = _cfg("LEVEL_ALERTS_MAX_PER_CYCLE", 5)
    directional = _cfg("LEVEL_ALERT_DIRECTIONAL", True)

    candidates = []
    for symbol in universe:
        price = exchange.get_last_price(symbol)
        if not price:
            continue
        ref = None
        if directional:
            cache.record_price(symbol, price)          # لكل رمز كل دورة، حتى قبل بناء مستوياته
            ref = cache.reference_price(symbol)
        levels = cache.get(symbol)
        if not levels:
            continue
        if directional and ref is None:
            continue                                   # تاريخ أسعار غير كافٍ لتحديد اتجاه الاقتراب
        for hit in levels_reached(levels, price, labels=labels, ref_price=ref):
            lv = hit["level"]
            key = f"{symbol}|{hit['label']}|{_fmt(lv['price'])}"
            if state.was_level_alerted(key):
                continue
            candidates.append((lv["weight"], abs(hit["dist_pct"]), symbol, hit, price, key))

    candidates.sort(key=lambda c: (-c[0], c[1]))
    sent = 0
    for _, _, symbol, hit, price, key in candidates[:max_per_cycle]:
        text = format_level_alert_ar(symbol, hit["label"], hit["level"], price, hit["dist_pct"])
        if notifier.send_text(notifier.state_chat_id, text):
            state.mark_level_alerted(key, cooldown_min)
            sent += 1
    return sent


# ----------------------------------------------------------------------
# 6) المرحلة 2: Sweep على قيعان الفريمات الكبيرة
# ----------------------------------------------------------------------
_DEFAULT_SWEEP_LABELS = {"ATL", "PML", "PWL", "PDL", "W_SUP", "W_LOW", "D_SUP"}


def iter_key_level_sweeps(df_15m, atr14, levels):
    """
    يولّد Sweeps (بنفس شكل liquidity_sweep.iter_liquidity_sweeps) لمستويات قاع رئيسية:
      شمعة 15M يكسر low فيها المستوى، ثم إغلاق فوقه + هامش خلال SWEEP_MAX_RECLAIM_CANDLES.
    شروط الصلاحية:
      - شمعة الكسر ضمن آخر SWEEP_RECENCY_CANDLES شمعة.
      - المستوى لم يُكسَر بإغلاق قبلها (ضمن KEY_LEVEL_SWEEP_PRIOR_CANDLES) -> Sweep نظيف.
      - SWEEP_MIN_ATR <= الاختراق <= KEY_LEVEL_SWEEP_MAX_ATR.
    swing_idx = None (المستوى ليس شمعة 15M)، وتُضاف "key_level" و"source".
    المستويات الأعلى وزنًا أولًا.
    """
    if not _cfg("KEY_LEVEL_SWEEP_ENABLED", True) or not levels:
        return
    if df_15m is None or len(df_15m) == 0 or atr14 is None or len(atr14) == 0:
        return

    labels = _cfg("KEY_LEVEL_SWEEP_LABELS", _DEFAULT_SWEEP_LABELS)
    n = len(df_15m)
    recency = _cfg("SWEEP_RECENCY_CANDLES", 8)
    prior = _cfg("KEY_LEVEL_SWEEP_PRIOR_CANDLES", 8)
    max_reclaim = _cfg("SWEEP_MAX_RECLAIM_CANDLES", 3)
    min_pen = _cfg("SWEEP_MIN_ATR", 0.20)
    max_pen = _cfg("KEY_LEVEL_SWEEP_MAX_ATR", 1.5)
    buf = _cfg("SWEEP_RECLAIM_BUFFER_ATR", 0.05)

    lows = df_15m["low"].to_numpy(dtype=float)
    closes = df_15m["close"].to_numpy(dtype=float)
    atrs = atr14.to_numpy(dtype=float)

    cands = [
        lv for lv in levels
        if lv["kind"] == "low" and (lv["label"] in labels or any(a in labels for a in lv.get("also", [])))
    ]
    cands.sort(key=lambda lv: -lv["weight"])
    start = max(1, n - recency)

    for lv in cands:
        p = lv["price"]
        for i in range(start, n):
            if not (lows[i] < p):
                continue
            w0 = max(0, i - prior)
            if i > w0 and closes[w0:i].min() < p:
                break                               # كُسر المستوى سابقًا بإغلاق: ليس Sweep نظيفًا
            atr_i = atrs[i]
            if not (atr_i == atr_i) or atr_i <= 0:
                break
            for r in range(i, min(n - 1, i + max_reclaim) + 1):
                atr_r = atrs[r] if (atrs[r] == atrs[r] and atrs[r] > 0) else atr_i
                if closes[r] > p + buf * atr_r:
                    sweep_low = float(lows[w0: r + 1].min())   # يشمل ذيولًا أعمق سبقت شمعة الكسر
                    pen_atr = (p - sweep_low) / atr_i
                    if min_pen <= pen_atr <= max_pen:
                        yield {
                            "swing_idx": None,
                            "swing_low": float(p),
                            "sweep_idx": int(i),
                            "reclaim_idx": int(r),
                            "sweep_low": sweep_low,
                            "penetration_atr": float(pen_atr),
                            "source": "key_level",
                            "key_level": {
                                "label": lv["label"], "tf": lv["tf"], "price": float(p),
                                "weight": lv["weight"], "also": lv.get("also", []),
                            },
                        }
                    break
            break                                   # أول كسر لهذا المستوى عولج


def describe_key_sweep_ar(sweep: dict | None) -> str:
    kl = (sweep or {}).get("key_level")
    if not kl:
        return ""
    return (
        f"🎯 Sweep لمستوى {LABEL_AR.get(kl['label'], kl['label'])} "
        f"({TF_AR.get(kl['tf'], kl['tf'])}) عند {_fmt(kl['price'])}"
    )


# ----------------------------------------------------------------------
# 7) المرحلة 2: هل تشكّل العملة قاعًا تاريخيًا؟
# ----------------------------------------------------------------------
def historical_low_status(levels, sweep_low, atr_val=None) -> dict | None:
    """
    قاع الـSweep عند القاع التاريخي (ATL) أو دونه أو ضمن HIST_LOW_TOL_PCT فوقه.
      new_low : sweep_low <= ATL (قاع تاريخي جديد)
      near    : أعلى من ATL بحد أقصى HIST_LOW_TOL_PCT
    يُرجع None إن لم يتحقق (أو لا يوجد ATL لقصر التاريخ).
    """
    if not levels or sweep_low is None:
        return None
    atl = next((lv for lv in levels if lv["label"] == "ATL" or "ATL" in lv.get("also", [])), None)
    if not atl:
        return None
    p = atl["price"]
    tol = _cfg("HIST_LOW_TOL_PCT", 1.0) / 100.0
    if sweep_low > p * (1 + tol):
        return None
    return {
        "is_historical_low": True,
        "status": "new_low" if sweep_low <= p else "near",
        "atl": float(p),
        "sweep_low": float(sweep_low),
        "dist_pct": round((sweep_low - p) / p * 100.0, 3),
    }


def describe_historical_low_ar(h: dict | None) -> str:
    if not h or not h.get("is_historical_low"):
        return ""
    if h["status"] == "new_low":
        return f"⭐ العملة سجّلت قاعًا تاريخيًا جديدًا (القاع السابق {_fmt(h['atl'])})"
    return f"⭐ العملة تشكّل قاعًا قرب القاع التاريخي {_fmt(h['atl'])} (يبعد {h['dist_pct']:+.2f}%)"
