"""
entry_engine.py
===============
الطبقة 8-9: إدارة الـ"Pending Setup" عبر دورات الفحص المتتالية.  (بوت شراء فقط)

منطقة الدخول تُختار بأولوية FVG -> Order Block -> Breaker Block -> OTE
(انظر entry_zones.py).

التفعيل (Trigger) يعتمد على بنية السعر/التدفق مباشرة عند منطقة الدخول
(OR بين أي من التأكيدات التالية، ثم تمرّ كلها عبر _confirm_candle_gate):

  1) Rejection Wick : مطرقة حقيقية -- الشمعة نفسها اخترقت منطقة الدخول، ذيل
                       سفلي طويل، ذيل علوي قصير، إغلاق قرب القمة، وحجم ذيل
                       له وزن بالنسبة للـATR (لا دوجي ميتة).
  2) Micro MSS       : بعد قاع تصحيحي داخل المنطقة، إغلاق فوق آخر قمة هابطة
                       (القمة التي سبقت القاع وما بعده) بشمعة ذات جسم حقيقي.
  3) Zone Reclaim    : (بلا تغيير -- قيد النقاش) لمس + إغلاق فوق سقف المنطقة.
  4) CVD / Delta      : لم يعد مسار تفعيل مستقلًا يكفي فيه "أي شمعة خضراء".
                       يُحتسب فقط إذا: دلتا شراء قوية + الشمعة نفسها اخترقت
                       المنطقة + أغلقت في الجزء العلوي منها (امتصاص + انعكاس).

بوابة الشمعة (_confirm_candle_gate): شمعة خضراء + إغلاق فوق منتصف المنطقة +
عدم المطاردة + قرب اللمس. وسقف المطاردة صار مبنيًا على المخاطرة الفعلية
عند إغلاق شمعة التأكيد (لا على مسافة ثابتة بالـATR من حافة المنطقة).

  5) Breakdown Reclaim: إن أُغلقت شمعة تحت المنطقة (بعد هامش CANCEL_ZONE_BUFFER_ATR)
                       داخل نافذة الارتداد (SETUP_EXPIRY_CANDLES) لا يُلغى الـsetup؛
                       ننتظر استعادة المنطقة: إغلاق فوق حدها السفلي بهامش 0.03 ATR، أو
                       شمعة صاعدة بحجم مرتفع. إن انتهت النافذة دون استعادة -> EXPIRE.
                       (إبطال الستوب وكسر قاع الـsweep يلغيان فورًا كما كان.)

RSI/EMA يُحسبان للتسجيل الثانوي فقط ولا يدخلان في قرار التفعيل.

ثوابت Config الجديدة اختيارية (لها قيم افتراضية عبر _cfg) فلا ينهار الكود
إن لم تُضَف بعد إلى config.py.
"""

from __future__ import annotations
from config import Config
from state_store import PendingSetup
from risk_engine import compute_stop_loss, compute_h1_levels


def _cfg(name: str, default):
    """قراءة آمنة لثابت اختياري من Config."""
    return getattr(Config, name, default)


def create_pending_setup(symbol: str, sweep: dict, displacement: dict, zone: dict, atr_val: float, now_ts: float, df_1h=None) -> PendingSetup:
    """
    zone: القاموس الموحَّد الناتج عن entry_zones.find_entry_zone() --
    {"type": "FVG"|"OB"|"BREAKER"|"OTE", "zone_low":..., "zone_high":..., "fresh": True, ...}
    ملاحظة: Breaker Block (BREAKER) مُفعَّل حاليًا ضمن سلسلة الأولوية
    FVG -> OB -> BREAKER -> OTE في entry_zones.py.
    """
    zone_low = zone["zone_low"]
    zone_high = zone["zone_high"]
    entry_price = zone_low + Config.ENTRY_ZONE_RATIO * (zone_high - zone_low)
    sl = compute_stop_loss(sweep["sweep_low"], atr_val, leg_high=zone.get("leg_high"))

    if zone.get("type") == "OTE":
        d = zone.get("detail") or {}
        if d.get("ote_mid") is not None:
            entry_price = float(d["ote_mid"])        # 0.705 صريحة

    # وقف الساعة من لحظة إنشاء الـsetup (وقف 15 دقيقة احتياط عند نقص البيانات)
    h1 = compute_h1_levels(df_1h, entry_price)
    if h1:
        sl = h1["sl"]

    return PendingSetup(
        symbol=symbol,
        swing_low=sweep["swing_low"],
        sweep_low=sweep["sweep_low"],
        fvg_low=zone_low,   # الاسم أُبقي للتوافق الخلفي -- انظر التعليق في state_store.py
        fvg_high=zone_high,
        entry_price=entry_price,
        sl=sl,
        atr_at_detection=atr_val,
        created_at_ts=now_ts,
        expires_after_candles=Config.SETUP_EXPIRY_CANDLES,
        zone_type=zone.get("type", "FVG"),
        detection_snapshot={"sweep": sweep, "displacement": displacement, "zone": zone},
    )


def _touch_level(setup) -> float:
    return setup.zone_low + Config.ZONE_TOUCH_RATIO * (setup.zone_high - setup.zone_low)

def signal_limit_entry(setup) -> float:
    """سعر الدخول (Limit) الذي تحمله الإشارة: داخل النصف العلوي من المنطقة (OTE: 0.705 كما هو)."""
    if setup.zone_type == "OTE":
        return float(setup.entry_price)
    ratio = float(_cfg("SIGNAL_ENTRY_ZONE_RATIO", 0.75))
    return float(setup.zone_low + ratio * (setup.zone_high - setup.zone_low))
  
# ---------------------------------------------------------------------------
# حالة "اختراق المنطقة للأسفل" (نافذة السماح بالارتداد)
# تُحفظ داخل setup.detection_snapshot (dict يُحفظ أصلًا مع الـsetup) كي لا نحتاج
# إضافة حقل جديد إلى PendingSetup في state_store.py.
# ---------------------------------------------------------------------------
_BREAK_KEY = "_zone_break"


def _is_zone_broken(setup) -> bool:
    snap = setup.detection_snapshot
    return bool(isinstance(snap, dict) and snap.get(_BREAK_KEY))


def _mark_zone_broken(setup, candle_ts: str) -> None:
    if not isinstance(setup.detection_snapshot, dict):
        setup.detection_snapshot = {}
    setup.detection_snapshot.setdefault(_BREAK_KEY, {"first_close_below_ts": candle_ts})


def _clear_zone_broken(setup) -> None:
    if isinstance(setup.detection_snapshot, dict):
        setup.detection_snapshot.pop(_BREAK_KEY, None)


def _zone_break_grace_active(setup) -> bool:
    """
    السماح بإغلاق تحت المنطقة دون إلغاء: فقط داخل نافذة الارتداد الأصلية
    (SETUP_EXPIRY_CANDLES) وليس أثناء المراقبة الثانوية.
    """
    return bool(
        _cfg("ZONE_BREAK_GRACE_ENABLED", True)
        and setup.status != "SECONDARY_WATCH"
        and setup.candles_waited <= setup.expires_after_candles   # الشمعة الـ12 نفسها ضمن النافذة
    )

_SLB_KEY = "_sl_breach"


def _sl_breach_state(setup):
    snap = setup.detection_snapshot
    return snap.get(_SLB_KEY) if isinstance(snap, dict) else None


def _invalidation_recovery(setup, last_low: float, candle_ts: str, reason_if_off: str):
    """
    ذيل تحت الـSL أو إغلاق تحت قاع الـSweep: بدل الإلغاء الفوري نسجّل أدنى قاع
    جديد وننتظر استعادة المنطقة. يُرجع None (التعافي مفتوح) أو نتيجة CANCEL.
    """
    atr = float(setup.atr_at_detection or 0.0)
    if not (_cfg("SL_BREACH_RECOVERY_ENABLED", True) and atr > 0 and _zone_break_grace_active(setup)):
        return {"action": "CANCEL", "reason": reason_if_off, "confirmation": None}

    if not isinstance(setup.detection_snapshot, dict):
        setup.detection_snapshot = {}
    st = setup.detection_snapshot.setdefault(_SLB_KEY, {"first_ts": candle_ts, "min_low": float(last_low)})
    if last_low < st["min_low"]:
        st["min_low"] = float(last_low)

    if (setup.sl - st["min_low"]) / atr > _cfg("SL_BREACH_MAX_DEPTH_ATR", 1.5):
        return {"action": "CANCEL", "reason": "sl_breach_too_deep", "confirmation": None}

    _mark_zone_broken(setup, candle_ts)
    return None
  
def _detect_breakdown_reclaim(df_15m, idx: int, setup, was_broken: bool) -> dict:
    """
    استعادة المنطقة بعد اختراقها للأسفل (تُفحص فقط إن كانت المنطقة مخترقة سابقًا):
      A) إغلاق فوق الحد السفلي للمنطقة بهامش BREAKDOWN_RECLAIM_BUFFER_ATR × ATR (0.03)
      B) أو شمعة صاعدة بحجم مرتفع (>= BREAKDOWN_RECLAIM_VOLUME_MULT × متوسط
         آخر BREAKDOWN_RECLAIM_VOLUME_LOOKBACK شمعة) تُغلق فوق الحد السفلي
    ثم تمرّ كلها عبر _confirm_candle_gate (أخضر، لا مطاردة، ...).
    """
    empty = {"confirmed": False, "price_reclaim": False, "volume_reclaim": False,
             "volume_ratio": None, "level": setup.zone_low}
    if not was_broken:
        return empty

    atr = float(setup.atr_at_detection or 0.0)
    level = float(setup.zone_low)
    o = float(df_15m["open"].iloc[idx])
    c = float(df_15m["close"].iloc[idx])
    buf = _cfg("BREAKDOWN_RECLAIM_BUFFER_ATR", 0.03) * atr

    price_reclaim = c > level + buf

    volume_ratio = None
    volume_reclaim = False
    if "volume" in df_15m.columns:
        lb = max(1, int(_cfg("BREAKDOWN_RECLAIM_VOLUME_LOOKBACK", 20)))
        if idx >= 1:
            prev = df_15m["volume"].iloc[max(0, idx - lb): idx]
            avg = float(prev.mean()) if len(prev) else 0.0
            if avg > 0:
                volume_ratio = float(df_15m["volume"].iloc[idx]) / avg
                volume_reclaim = (
                    volume_ratio >= _cfg("BREAKDOWN_RECLAIM_VOLUME_MULT", 1.5)
                    and c > o and c > level
                )

    return {
        "confirmed": bool(price_reclaim or volume_reclaim),
        "price_reclaim": bool(price_reclaim),
        "volume_reclaim": bool(volume_reclaim),
        "volume_ratio": volume_ratio,
        "level": level,
    }


def _detect_rejection_wick(df_15m, idx: int, setup) -> dict:
    """
    مطرقة شرائية حقيقية عند منطقة الدخول. كل الشروط على نفس الشمعة:
      - اخترقت منطقة الدخول (low <= مستوى اللمس)  -> ليست مطرقة "في الهواء"
      - الذيل السفلي >= REJECTION_WICK_MIN_RATIO من المدى
      - الإغلاق في أعلى المدى (>= REJECTION_CLOSE_POSITION_MIN)
      - الذيل العلوي <= REJECTION_UPPER_WICK_MAX_RATIO  -> يستبعد Spinning Top
      - الذيل السفلي >= REJECTION_MIN_WICK_ATR * ATR     -> يستبعد الدوجي الميتة
    """
    o = float(df_15m["open"].iloc[idx])
    h = float(df_15m["high"].iloc[idx])
    l = float(df_15m["low"].iloc[idx])
    c = float(df_15m["close"].iloc[idx])

    candle_range = h - l
    if candle_range <= 0:
        return {
            "confirmed": False, "lower_wick_ratio": 0.0, "upper_wick_ratio": 0.0,
            "close_position": 0.0, "touched_zone": False,
        }

    lower_wick = min(o, c) - l
    upper_wick = h - max(o, c)
    lower_wick_ratio = lower_wick / candle_range
    upper_wick_ratio = upper_wick / candle_range
    close_position = (c - l) / candle_range  # 0 = عند القاع، 1 = عند القمة

    atr = float(setup.atr_at_detection or 0.0)
    touched_zone = l <= _touch_level(setup)

    confirmed = (
        touched_zone
        and lower_wick_ratio >= Config.REJECTION_WICK_MIN_RATIO
        and close_position >= Config.REJECTION_CLOSE_POSITION_MIN
        and upper_wick_ratio <= _cfg("REJECTION_UPPER_WICK_MAX_RATIO", 0.25)
        and lower_wick >= _cfg("REJECTION_MIN_WICK_ATR", 0.20) * atr
    )
    return {
        "confirmed": bool(confirmed),
        "lower_wick_ratio": lower_wick_ratio,
        "upper_wick_ratio": upper_wick_ratio,
        "close_position": close_position,
        "touched_zone": touched_zone,
    }


def _detect_micro_mss(df_15m, idx: int, setup) -> dict:
    """
    كسر هيكل مصغّر مرتبط باللمس:
      1) نبحث عن أدنى قاع (pullback_low) خلال آخر MICRO_MSS_LOOKBACK شمعة
         شاملة الشمعة الحالية؛ يجب أن يكون داخل منطقة الدخول (<= مستوى اللمس)
         وألا يكون هو الشمعة الحالية (وإلا لا يوجد انعكاس بعد).
      2) micro_high = أعلى قمة من MSS_PIVOT_BARS شمعة قبل القاع وحتى الشمعة
         السابقة للحالية (أي آخر قمة هابطة سبقت القاع وما تلاه).
      3) التأكيد: إغلاق الشمعة الحالية فوق micro_high، وجسمها >= MSS_MIN_BODY_ATR * ATR.
    """
    n = max(1, int(Config.MICRO_MSS_LOOKBACK))
    start = max(0, idx - n)
    if idx - start < 1:
        return {"confirmed": False, "micro_high": None, "pullback_low": None}

    lows = df_15m["low"].iloc[start: idx + 1].values
    pos = start + int(lows.argmin())
    pullback_low = float(df_15m["low"].iloc[pos])

    if pos >= idx or pullback_low > _touch_level(setup):
        return {"confirmed": False, "micro_high": None, "pullback_low": pullback_low}

    pivot_bars = max(0, int(_cfg("MSS_PIVOT_BARS", 2)))
    micro_high = float(df_15m["high"].iloc[max(0, pos - pivot_bars): idx].max())

    o = float(df_15m["open"].iloc[idx])
    c = float(df_15m["close"].iloc[idx])
    atr = float(setup.atr_at_detection or 0.0)
    body_ok = (c - o) >= _cfg("MSS_MIN_BODY_ATR", 0.30) * atr

    return {
        "confirmed": bool(c > micro_high and body_ok),
        "micro_high": micro_high,
        "pullback_low": pullback_low,
    }


def _detect_zone_reclaim(df_15m, idx: int, setup) -> dict:
    # (بلا تغيير -- قيد النقاش)
    if not Config.ZONE_RECLAIM_CONFIRM_ENABLED:
        return {"confirmed": False}
    low = float(df_15m["low"].iloc[idx])
    close = float(df_15m["close"].iloc[idx])
    confirmed = (low <= _touch_level(setup)) and (close > setup.zone_high)
    return {"confirmed": confirmed, "close": close, "zone_high": setup.zone_high}


def _detect_cvd_confirmation(delta_info: dict | None, df_15m, idx: int, setup) -> dict:
    """
    delta_info: ناتج exchange_client.fetch_last_candle_delta()، أو None إن تعذّر
    جلبه (لا يُسبب أي خطأ -- لا تُعتبر هذه الوسيلة "مؤكِّدة" حينها).

    الدلتا وحدها لا تكفي (أي شمعة خضراء لها دلتا موجبة تقريبًا). التأكيد يتطلب:
      - delta_ratio >= CVD_DELTA_RATIO_MIN
      - الشمعة نفسها اخترقت منطقة الدخول
      - الإغلاق في الجزء العلوي من الشمعة (>= CVD_MIN_CLOSE_POSITION)
    """
    if not delta_info:
        return {"confirmed": False, "delta_ratio": None}
    delta_ratio = delta_info.get("delta_ratio")
    delta_ok = delta_ratio is not None and delta_ratio >= Config.CVD_DELTA_RATIO_MIN

    h = float(df_15m["high"].iloc[idx])
    l = float(df_15m["low"].iloc[idx])
    c = float(df_15m["close"].iloc[idx])
    candle_range = h - l
    close_position = (c - l) / candle_range if candle_range > 0 else 0.0
    touched_zone = l <= _touch_level(setup)

    confirmed = bool(
        delta_ok
        and touched_zone
        and close_position >= _cfg("CVD_MIN_CLOSE_POSITION", 0.60)
    )
    return {
        "confirmed": confirmed,
        "delta_ratio": delta_ratio,
        "delta_ok": bool(delta_ok),
        "touched_zone": touched_zone,
        "close_position": close_position,
    }


def _secondary_momentum_snapshot(rsi14, ema_fast_series, ema_slow_series) -> dict:
    """
    RSI/EMA -- لأغراض التسجيل الثانوي فقط (score_momentum في scoring.py)،
    لا تدخل في قرار التفعيل. أي من المدخلات قد تكون None (اختيارية).
    """
    rsi_val = None
    rsi_rising = False
    if rsi14 is not None and len(rsi14) > 0 and rsi14.iloc[-1] == rsi14.iloc[-1]:
        rsi_val = float(rsi14.iloc[-1])
        if len(rsi14) > 1 and rsi14.iloc[-2] == rsi14.iloc[-2]:
            rsi_rising = rsi_val > float(rsi14.iloc[-2])

    ema_ok = False
    if ema_fast_series is not None and ema_slow_series is not None:
        ema_ok = float(ema_fast_series.iloc[-1]) > float(ema_slow_series.iloc[-1])

    return {"rsi_value": rsi_val, "rsi_rising": rsi_rising, "ema_fast_gt_slow": ema_ok}


def _in_ote_killzone(candle_open_ts) -> bool:
    import pandas as pd
    from zoneinfo import ZoneInfo
    t = pd.Timestamp(candle_open_ts)
    t = t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
    t = t + pd.Timedelta(minutes=Config.BAR_MINUTES_15M)    # وقت الإغلاق = وقت صدور الإشارة
    ny = t.tz_convert(ZoneInfo("America/New_York"))
    h = ny.hour + ny.minute / 60.0
    return any(s <= h < e for s, e in Config.OTE_KILLZONES)


def _confirm_candle_gate(df_15m, idx: int, setup, require_mid: bool | None = None) -> dict:
    """
    بوابة موحّدة لشمعة التأكيد (شراء فقط):
      - الشمعة خضراء
      - الإغلاق فوق منتصف المنطقة
      - لا مطاردة: المخاطرة عند إغلاق التأكيد الفعلي (close - SL) لا تتجاوز
        MAX_CHASE_RISK_MULT × المخاطرة المخططة (entry_price - SL)
      - قرب اللمس: إحدى آخر CONFIRM_ZONE_PROXIMITY_CANDLES شموع لمست المنطقة
    """
    if require_mid is None:
        require_mid = Config.TRIGGER_REQUIRE_CLOSE_ABOVE_MID
    o = float(df_15m["open"].iloc[idx])
    c = float(df_15m["close"].iloc[idx])
    l = float(df_15m["low"].iloc[idx])
    zone_mid = setup.zone_low + 0.5 * (setup.zone_high - setup.zone_low)

    planned_risk = float(setup.entry_price) - float(setup.sl)
    chase_mult = float(_cfg("MAX_CHASE_RISK_MULT", 1.30))
    max_close = None
    risk_mult_now = None
    if planned_risk > 0:
        max_close = float(setup.sl) + chase_mult * planned_risk
        risk_mult_now = (c - float(setup.sl)) / planned_risk

    reasons = []
    if Config.CONFIRM_REQUIRE_BULLISH_CANDLE and not (c > o):
        # استثناء: حمراء لمست المنطقة وأغلقت فوق حدها العلوي كاملًا = استعادة كاملة
        full_reclaim = bool(
            _cfg("BEARISH_OK_IF_CLOSE_ABOVE_ZONE", True)
            and l <= _touch_level(setup) and c > setup.zone_high
        )
        if not full_reclaim:
            reasons.append("bearish_candle")
    if require_mid and c <= zone_mid:
        reasons.append("close_not_above_zone_mid")
    if _cfg("CHASE_BLOCKS_CONFIRMATION", False) and max_close is not None and c > max_close:
        reasons.append("price_extended_chasing")

    k = max(1, int(Config.CONFIRM_ZONE_PROXIMITY_CANDLES))
    recent_low = float(df_15m["low"].iloc[max(0, idx - k + 1): idx + 1].min())
    if recent_low > _touch_level(setup):
        reasons.append("no_recent_zone_touch")

    return {
        "ok": not reasons,
        "reasons": reasons,
        "zone_mid": zone_mid,
        "max_close": max_close,
        "risk_mult_now": risk_mult_now,
    }


def evaluate_pending_setup(
    setup: PendingSetup,
    df_15m,
    rsi14=None,
    ema_fast_series=None,
    ema_slow_series=None,
    delta_info: dict | None = None,
) -> dict:
    """
    يُستدعى مرة واحدة لكل شمعة 15M جديدة مغلقة على نفس الرمز.
    delta_info اختياري (انظر _detect_cvd_confirmation) -- تمريره None آمن تمامًا.
    يُرجع dict: {"action": "TRIGGER"|"CANCEL"|"EXPIRE"|"SECONDARY_WATCH_ENTER"|"WAIT",
                 "reason": str, "confirmation": dict|None}
    """
    last_close = float(df_15m["close"].iloc[-1])
    last_low = float(df_15m["low"].iloc[-1])
    last_idx = len(df_15m) - 1

    current_candle_ts = str(df_15m.index[-1])   # نص، آمن للحفظ في JSON
    if setup.last_evaluated_candle_ts is None or current_candle_ts != str(setup.last_evaluated_candle_ts):
        setup.candles_waited += 1
        setup.last_evaluated_candle_ts = current_candle_ts

    # الحد الفعلي لانتهاء الصلاحية يمتد فقط إذا كان الـsetup في مراقبة ثانوية
    # بالفعل (يُحسب على حالة setup.status *قبل* أي تعديل في هذا الاستدعاء)
    effective_expiry_candles = setup.expires_after_candles
    if Config.SECONDARY_WATCH_ENABLED and setup.status == "SECONDARY_WATCH":
        effective_expiry_candles += Config.SECONDARY_WATCH_EXPIRY_CANDLES

    # 1) إبطال سعري حقيقي (يعمل بنفس القوة أثناء المراقبة الثانوية)
    if Config.CANCEL_ON_SL_WICK_BREACH and last_low < setup.sl:
        _res = _invalidation_recovery(setup, last_low, current_candle_ts, "sl_breached_by_wick")
        if _res:
            return _res

    # حالة الاختراق قبل هذه الشمعة (تُستخدم لكشف الاستعادة)
    was_broken = _is_zone_broken(setup) or (_sl_breach_state(setup) is not None)

    _cancel_buf = Config.CANCEL_ZONE_BUFFER_ATR * (setup.atr_at_detection or 0.0)
    if Config.CANCEL_ON_FULL_CLOSE_BELOW_FVG and last_close < (setup.zone_low - _cancel_buf):
        if _zone_break_grace_active(setup):
            # داخل نافذة الارتداد: لا إلغاء؛ ننتظر استعادة المنطقة حتى نهاية النافذة
            _mark_zone_broken(setup, current_candle_ts)
        else:
            return {"action": "CANCEL", "reason": "close_below_entry_zone", "confirmation": None}

    # 2) إبطال: انكسار قاع الـsweep نفسه
    if Config.CANCEL_ON_SWEEP_LOW_INVALIDATED and last_close < setup.sweep_low:
        _res = _invalidation_recovery(setup, last_low, current_candle_ts, "sweep_low_invalidated")
        if _res:
            return _res

    # OTE فقط: امتداد الموجة لقمة أعلى قبل أي لمس يُبطل النطاق (الساق تغيّرت)
    if setup.zone_type == "OTE" and not setup.retracement_touched:
        _z = (setup.detection_snapshot or {}).get("zone") or {}
        _lh = _z.get("leg_high") or (_z.get("detail") or {}).get("leg_high")
        if _lh and float(df_15m["high"].iloc[-1]) > float(_lh):
            return {"action": "CANCEL", "reason": "ote_leg_extended", "confirmation": None}

    # 3) هل لمس السعر منطقة الدخول؟
    if not setup.retracement_touched and last_low <= _touch_level(setup):
        setup.retracement_touched = True

    if setup.retracement_touched:
        rejection = _detect_rejection_wick(df_15m, last_idx, setup)
        mss = _detect_micro_mss(df_15m, last_idx, setup)
        cvd = _detect_cvd_confirmation(delta_info, df_15m, last_idx, setup)
        reclaim = _detect_zone_reclaim(df_15m, last_idx, setup)
        bd = _detect_breakdown_reclaim(df_15m, last_idx, setup, was_broken)

        # الإغلاق عاد فوق مستوى الاستعادة -> انتهت حالة "المنطقة مخترقة"
        if was_broken:
            _buf = _cfg("BREAKDOWN_RECLAIM_BUFFER_ATR", 0.03) * float(setup.atr_at_detection or 0.0)
            if last_close > setup.zone_low + _buf:
                _clear_zone_broken(setup)

        main_confirmed = bool(rejection["confirmed"] or mss["confirmed"]
                              or reclaim["confirmed"] or cvd["confirmed"])
        _raw_main_confirmed = main_confirmed
        bd_confirmed = bool(bd["confirmed"])
        _slb = _sl_breach_state(setup)
        _full_reclaim_after_breach = False
        if _slb is not None and _cfg("SL_BREACH_REQUIRE_VOLUME_RECLAIM", True):
            # بعد اختراق الستوب: استعادة بحجم، أو استعادة كاملة فوق سقف المنطقة (بعد لمسها)
            _full_reclaim_after_breach = bool(_cfg("SL_BREACH_ALLOW_FULL_RECLAIM", True) and reclaim["confirmed"])
            main_confirmed = _full_reclaim_after_breach
            bd_confirmed = bool(bd["volume_reclaim"])
        _slb_suppressed = bool(_slb is not None and _raw_main_confirmed
                               and not main_confirmed and not bd_confirmed)

        killzone_blocked = False
        if ((main_confirmed or bd_confirmed) and setup.zone_type == "OTE"
                and Config.OTE_USE_KILLZONES
                and not _in_ote_killzone(df_15m.index[-1])):
            main_confirmed = False           # تجاهل الإشارة خارج الـKillzone
            bd_confirmed = False
            killzone_blocked = True

        if rejection["confirmed"]:
            main_method = "rejection_wick"
        elif mss["confirmed"]:
            main_method = "micro_mss"
        elif reclaim["confirmed"]:
            main_method = "zone_reclaim"
        elif cvd["confirmed"]:
            main_method = "cvd"
        else:
            main_method = None

        if _full_reclaim_after_breach:
            main_method = "zone_reclaim"
        detected_method = main_method or ("breakdown_reclaim" if bd["confirmed"] else None)

        confirmation = {
            "method": detected_method,
            "rejection_wick": rejection,
            "micro_mss": mss,
            "zone_reclaim": reclaim,
            "cvd": cvd,
            "breakdown_reclaim": bd,
            **_secondary_momentum_snapshot(rsi14, ema_fast_series, ema_slow_series),
        }

        # بوابة الشمعة: المسارات العادية بالبوابة الافتراضية، واستعادة الاختراق
        # بالبوابة نفسها (مع إمكانية إسقاط شرط "فوق المنتصف" لها فقط عبر Config)
        gate = _confirm_candle_gate(df_15m, last_idx, setup)
        gate_used = gate
        trigger_method = None
        if main_confirmed and gate["ok"]:
            trigger_method = main_method
        if trigger_method is None and bd_confirmed:
            bd_require_mid = bool(Config.TRIGGER_REQUIRE_CLOSE_ABOVE_MID) and bool(
                _cfg("BREAKDOWN_RECLAIM_REQUIRE_MID", True))
            gate_bd = _confirm_candle_gate(df_15m, last_idx, setup, require_mid=bd_require_mid)
            if gate_bd["ok"]:
                trigger_method = "breakdown_reclaim"
                gate_used = gate_bd
            elif not main_confirmed:
                gate_used = gate_bd
        confirmation["candle_gate"] = gate_used
        gate_blocked = bool((main_confirmed or bd_confirmed) and trigger_method is None)
        _blk_reasons = (
            list(gate_used["reasons"]) if gate_blocked
            else (["sl_breach_needs_volume_or_full_reclaim"] if _slb_suppressed else [])
        )
        if _blk_reasons and isinstance(setup.detection_snapshot, dict):
            _blk = setup.detection_snapshot.setdefault("_blocked", [])
            if not _blk or _blk[-1].get("ts") != current_candle_ts:
                _blk.append({
                    "ts": current_candle_ts, "method": detected_method,
                    "reasons": _blk_reasons,
                    "close": last_close, "zone_high": float(setup.zone_high),
                })
                del _blk[:-10]
              
        if trigger_method is not None:
            confirmation["method"] = trigger_method
            if _slb is not None and _slb["min_low"] < setup.sl:
                _atr = float(setup.atr_at_detection or 0.0)
                _new_sl = _slb["min_low"] - Config.SL_BUFFER_ATR_MULT * _atr
                _planned = float(setup.entry_price) - float(setup.sl)
                if _planned > 0 and (min(last_close, signal_limit_entry(setup)) - _new_sl) > _cfg("SL_BREACH_MAX_RISK_MULT", 2.0) * _planned:
                    return {"action": "CANCEL", "reason": "sl_breach_risk_too_wide", "confirmation": confirmation}
                # لا نعدّل setup.sl هنا (evaluate_with_catchup قد يتجاهل تفعيلًا قديمًا)؛
                # الستوب الجديد يُمرَّر داخل confirmation ويطبّقه main.py عند التفعيل الفعلي.
                confirmation["sl_recovery"] = {
                    "new_sl": _new_sl, "old_sl": float(setup.sl), "breach_low": _slb["min_low"],
                }
            return {
                "action": "TRIGGER",
                "reason": f"price_action_confirmed_{trigger_method}",
                "confirmation": confirmation,
            }

        if setup.candles_waited >= effective_expiry_candles:
            # انتهت نافذة الارتداد والمنطقة ما زالت مخترقة ولم تُستعد -> إلغاء نهائي
            # (بدون مراقبة ثانوية)
            if _is_zone_broken(setup):
                return {"action": "EXPIRE", "reason": "zone_broken_no_reclaim_in_window", "confirmation": confirmation}
            if Config.SECONDARY_WATCH_ENABLED and setup.status != "SECONDARY_WATCH":
                setup.status = "SECONDARY_WATCH"
                return {"action": "SECONDARY_WATCH_ENTER", "reason": "price_confirmation_not_reached_before_expiry", "confirmation": confirmation}
            return {"action": "EXPIRE", "reason": "price_confirmation_not_reached_before_expiry", "confirmation": confirmation}

        _reason = "waiting_price_action_confirmation"
        if killzone_blocked:
            _reason = "confirmation_blocked_outside_ote_killzone"
        elif gate_blocked:
            _reason = "confirmation_blocked_" + "+".join(gate_used["reasons"])
        elif _is_zone_broken(setup):
            _reason = "zone_broken_waiting_reclaim"
        return {"action": "WAIT", "reason": _reason, "confirmation": confirmation}

    # 4) لم يلمس السعر منطقة الدخول بعد إطلاقًا
    if setup.candles_waited >= effective_expiry_candles:
        if Config.SECONDARY_WATCH_ENABLED and setup.status != "SECONDARY_WATCH":
            setup.status = "SECONDARY_WATCH"
            return {"action": "SECONDARY_WATCH_ENTER", "reason": "no_retracement_before_expiry", "confirmation": None}
        return {"action": "EXPIRE", "reason": "no_retracement_before_expiry", "confirmation": None}

    return {"action": "WAIT", "reason": "waiting_retracement", "confirmation": None}


def evaluate_with_catchup(setup, df_15m, **kw) -> dict:
    """
    تعويض الشموع الفائتة (إن تأخرت دورة الفحص) ثم تقييم الشمعة الحالية.

    ملاحظة مهمة: **kw (delta_info / rsi14 / ema) تخصّ الشمعة الأخيرة فقط، لذلك
    لا تُمرَّر عمدًا إلى تقييم الشموع القديمة (تمريرها يُقيّم شموعًا قديمة ببيانات
    الشمعة الحالية). تُمرَّر فقط في التقييم النهائي للشمعة الحالية.
    """
    import pandas as pd
    last_ts = setup.last_evaluated_candle_ts
    if last_ts is None:
        return evaluate_pending_setup(setup, df_15m, **kw)
    try:
        newer = df_15m.index[df_15m.index > pd.Timestamp(last_ts)]
    except Exception:
        return evaluate_pending_setup(setup, df_15m, **kw)
    if len(newer) <= 1:
        return evaluate_pending_setup(setup, df_15m, **kw)

    secondary_event = None
    for ts in newer[:-1]:
        result = evaluate_pending_setup(setup, df_15m.loc[:ts])
        action = result["action"]

        # TRIGGER على شمعة قديمة يُتجاهل (لمنع الشراء المتأخر بسعر اليوم الحالي)
        if action in ("TRIGGER", "WAIT"):
            continue

        # الدخول في المراقبة الثانوية لا يُنهي الاستدراك: حالة الـsetup تغيّرت
        # فعلًا، ويجب أن تُقيَّم الشمعة الحالية (وإلا تضيع فرصة تفعيل حيّة)
        if action == "SECONDARY_WATCH_ENTER":
            if secondary_event is None:
                secondary_event = result
            continue

        # CANCEL أو EXPIRE: ينتهي الـsetup فورًا
        return result

    # الشمعة الحالية الأحدث هي الوحيدة المسموح لها بالتفعيل
    final = evaluate_pending_setup(setup, df_15m, **kw)
    if final["action"] == "WAIT" and secondary_event is not None:
        return secondary_event      # لا نُضيع حدث الدخول في المراقبة الثانوية
    return final
