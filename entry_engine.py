"""
entry_engine.py
================
الطبقة 8-9: إدارة الـ"Pending Setup" عبر دورات الفحص المتتالية.

منطقة الدخول نفسها لم تعد مقتصرة على FVG فقط -- تُختار بأولوية FVG -> Order
Block -> Breaker Block -> OTE (انظر entry_zones.py)، لتغطية حالات
Sweep+Displacement صحيحة كانت ستُفقَد سابقًا لعدم تشكّل فجوة سعرية.

كذلك التفعيل (Trigger) لم يعد يعتمد على RSI/EMA (مؤشرات متأخرة تعتمد على
متوسطات لأسعار سابقة، فتلتقط بداية الموجة الصاعدة بعد فوات جزء منها).
بدلًا من ذلك، بمجرد لمس منطقة الدخول المُختارة (50% من عرضها)، يُفعَّل الدخول
عند تحقق أي من شروط بنية سعر/تدفق مباشرة (OR وليس AND):

  1) Rejection Wick : ذيل سفلي طويل + إغلاق في الجزء العلوي من الشمعة نفسها
                       التي لمست منطقة الدخول -- تأكيد فوري بلا أي تأخير.
  2) Micro MSS       : كسر أعلى قمة محلية جدًا (آخر عدة شموع) -- بداية انعكاس
                       داخل منطقة الدخول نفسها.
  3) CVD / Delta      : انعكاس ضغط الشراء الحقيقي (Taker Buy - Taker Sell)
                       على نفس الشمعة التي لمست منطقة الدخول -- أقرب فعليًا
                       لـ"بداية الموجة" لأنه يقيس ضغط الشراء لحظيًا، لا نتيجة
                       حسابية متأخرة عنه. اختياري: يُتجاوز بأمان إن تعذّر
                       جلب بيانات CVD (delta_info=None) دون أي كسر.

كل الشروط تُفحص على بيانات 15M نفسها (بدون الحاجة لفريم أدنى إضافي لـWick/MSS،
حفاظًا على نفس عدد طلبات الشبكة؛ CVD يتطلب طلبًا إضافيًا خفيفًا -- انظر
exchange_client.fetch_last_candle_delta وكيفية استدعائه بشكل مشروط في main.py).
RSI/EMA ما زالا يُحسبان ويُمرَّران ضمن confirmation لكن فقط كمكوّن تسجيل ثانوي
(momentum score في scoring.py) -- لا يدخلان في قرار التفعيل إطلاقًا.
"""

from __future__ import annotations
from config import Config
from state_store import PendingSetup
from risk_engine import compute_stop_loss


def create_pending_setup(symbol: str, sweep: dict, displacement: dict, zone: dict, atr_val: float, now_ts: float) -> PendingSetup:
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


def _detect_rejection_wick(df_15m, idx: int) -> dict:
    """
    ذيل سفلي طويل (رفض للسعر) + إغلاق في الجزء العلوي من نفس الشمعة.
    يُفحص على الشمعة نفسها التي لمست منطقة الدخول -- تأكيد بلا أي تأخير زمني.
    """
    o = float(df_15m["open"].iloc[idx])
    h = float(df_15m["high"].iloc[idx])
    l = float(df_15m["low"].iloc[idx])
    c = float(df_15m["close"].iloc[idx])

    candle_range = h - l
    if candle_range <= 0:
        return {"confirmed": False, "lower_wick_ratio": 0.0, "close_position": 0.0}

    lower_wick = min(o, c) - l
    lower_wick_ratio = lower_wick / candle_range
    close_position = (c - l) / candle_range  # 0 = عند القاع، 1 = عند القمة

    confirmed = (
        lower_wick_ratio >= Config.REJECTION_WICK_MIN_RATIO
        and close_position >= Config.REJECTION_CLOSE_POSITION_MIN
    )
    return {
        "confirmed": confirmed,
        "lower_wick_ratio": lower_wick_ratio,
        "close_position": close_position,
    }


def _detect_micro_mss(df_15m, idx: int) -> dict:
    """
    كسر أعلى قمة محلية جدًا خلال آخر MICRO_MSS_LOOKBACK شمعة (قبل idx، غير
    شاملة) -- نافذة أصغر بكثير من minor_swing_high المستخدمة في الـdisplacement،
    لأن المقصود هنا بداية انعكاس محلية داخل منطقة الدخول نفسها، لا بنية أوسع.
    """
    lookback_start = max(0, idx - Config.MICRO_MSS_LOOKBACK)
    if lookback_start >= idx:
        return {"confirmed": False, "micro_high": None}

    micro_high = float(df_15m["high"].iloc[lookback_start:idx].max())
    close = float(df_15m["close"].iloc[idx])
    confirmed = close > micro_high
    return {"confirmed": confirmed, "micro_high": micro_high}

def _touch_level(setup) -> float:
    return setup.zone_low + Config.ZONE_TOUCH_RATIO * (setup.zone_high - setup.zone_low)
  
def _detect_zone_reclaim(df_15m, idx: int, setup) -> dict:
    if not Config.ZONE_RECLAIM_CONFIRM_ENABLED:
        return {"confirmed": False}
    low = float(df_15m["low"].iloc[idx])
    close = float(df_15m["close"].iloc[idx])
    confirmed = (low <= _touch_level(setup)) and (close > setup.zone_high)
    return {"confirmed": confirmed, "close": close, "zone_high": setup.zone_high}
  
def _detect_cvd_confirmation(delta_info: dict | None) -> dict:
    """
    delta_info: ناتج exchange_client.fetch_last_candle_delta()، أو None إن
    تعذّر جلبه (لا يُسبب أي خطأ -- فقط لا تُعتبر هذه الوسيلة "مؤكِّدة" حينها).
    """
    if not delta_info:
        return {"confirmed": False, "delta_ratio": None}
    delta_ratio = delta_info.get("delta_ratio")
    confirmed = delta_ratio is not None and delta_ratio >= Config.CVD_DELTA_RATIO_MIN
    return {"confirmed": confirmed, "delta_ratio": delta_ratio}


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

def _confirm_candle_gate(df_15m, idx: int, setup) -> dict:
    """بوابة موحّدة لشمعة التأكيد: لون الشمعة + موقع الإغلاق من المنطقة + حد المطاردة."""
    o = float(df_15m["open"].iloc[idx])
    c = float(df_15m["close"].iloc[idx])
    zone_mid = setup.zone_low + 0.5 * (setup.zone_high - setup.zone_low)
    max_close = setup.zone_high + Config.MAX_CHASE_ATR * (setup.atr_at_detection or 0.0)

    reasons = []
    if Config.CONFIRM_REQUIRE_BULLISH_CANDLE and not (c > o):
        reasons.append("bearish_candle")
    if Config.TRIGGER_REQUIRE_CLOSE_ABOVE_MID and c <= zone_mid:
        reasons.append("close_not_above_zone_mid")
    if c > max_close:
        reasons.append("price_extended_chasing")
    k = max(1, Config.CONFIRM_ZONE_PROXIMITY_CANDLES)
    recent_low = float(df_15m["low"].iloc[max(0, idx - k + 1): idx + 1].min())
    if recent_low > _touch_level(setup):
        reasons.append("no_recent_zone_touch")
    return {"ok": not reasons, "reasons": reasons, "zone_mid": zone_mid, "max_close": max_close}
  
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

    # جديد: الحد الفعلي لانتهاء الصلاحية يمتد فقط إذا كان الـsetup في مراقبة
    # ثانوية بالفعل (يُحسب على حالة setup.status *قبل* أي تعديل في هذا الاستدعاء)
    effective_expiry_candles = setup.expires_after_candles
    if Config.SECONDARY_WATCH_ENABLED and setup.status == "SECONDARY_WATCH":
        effective_expiry_candles += Config.SECONDARY_WATCH_EXPIRY_CANDLES

    # 1) إبطال: إغلاق شمعة كامل تحت الحافة السفلى لمنطقة الدخول -- بلا تغيير،
    #    يعمل بنفس القوة أثناء المراقبة الثانوية أيضًا (حماية سعرية حقيقية،
    #    لا علاقة لها بالوقت المنقضي)
    if Config.CANCEL_ON_SL_WICK_BREACH and last_low < setup.sl:
        return {"action": "CANCEL", "reason": "sl_breached_by_wick", "confirmation": None}

    _cancel_buf = Config.CANCEL_ZONE_BUFFER_ATR * (setup.atr_at_detection or 0.0)
    if Config.CANCEL_ON_FULL_CLOSE_BELOW_FVG and last_close < (setup.zone_low - _cancel_buf):
        return {"action": "CANCEL", "reason": "close_below_entry_zone", "confirmation": None}
      

    # 2) إبطال: انكسار قاع الـsweep نفسه -- بلا تغيير
    if Config.CANCEL_ON_SWEEP_LOW_INVALIDATED and last_close < setup.sweep_low:
        return {"action": "CANCEL", "reason": "sweep_low_invalidated", "confirmation": None}

    # OTE فقط: امتداد الموجة لقمة أعلى قبل أي لمس يُبطل النطاق (الساق تغيّرت)
    if setup.zone_type == "OTE" and not setup.retracement_touched:
        _z = (setup.detection_snapshot or {}).get("zone") or {}
        _lh = _z.get("leg_high") or (_z.get("detail") or {}).get("leg_high")
        if _lh and float(df_15m["high"].iloc[-1]) > float(_lh):
            return {"action": "CANCEL", "reason": "ote_leg_extended", "confirmation": None}
          
    # 3) هل لمس السعر منطقة الدخول؟ -- بلا تغيير
    if not setup.retracement_touched and last_low <= _touch_level(setup):
        setup.retracement_touched = True

    if setup.retracement_touched:
        rejection = _detect_rejection_wick(df_15m, last_idx)
        mss = _detect_micro_mss(df_15m, last_idx)
        cvd = _detect_cvd_confirmation(delta_info)
        reclaim = _detect_zone_reclaim(df_15m, last_idx, setup)
        price_confirmed = (rejection["confirmed"] or mss["confirmed"] or reclaim["confirmed"] or cvd["confirmed"])
        if (price_confirmed and setup.zone_type == "OTE"
                and Config.OTE_USE_KILLZONES
                and not _in_ote_killzone(df_15m.index[-1])):
            price_confirmed = False          # تجاهل الإشارة خارج الـKillzone

        if rejection["confirmed"]:
            method = "rejection_wick"
        elif mss["confirmed"]:
            method = "micro_mss"
        elif reclaim["confirmed"]:          # بعد فرع micro_mss مباشرة
            method = "zone_reclaim"
        elif cvd["confirmed"]:
            method = "cvd"
        else:
            method = None

        confirmation = {
            "method": method,
            "rejection_wick": rejection,
            "micro_mss": mss,
            "zone_reclaim": reclaim,
            "cvd": cvd,
            **_secondary_momentum_snapshot(rsi14, ema_fast_series, ema_slow_series),
        }

        gate = _confirm_candle_gate(df_15m, last_idx, setup)
        confirmation["candle_gate"] = gate
        gate_blocked = bool(price_confirmed and not gate["ok"])
        if gate_blocked:
            price_confirmed = False      # يكمل المسار: WAIT أو انتهاء أو مراقبة ثانوية بشكل طبيعي
          
        if price_confirmed:
            return {
                "action": "TRIGGER",
                "reason": f"price_action_confirmed_{confirmation['method']}",
                "confirmation": confirmation,
            }

        if setup.candles_waited >= effective_expiry_candles:
            if Config.SECONDARY_WATCH_ENABLED and setup.status != "SECONDARY_WATCH":
                setup.status = "SECONDARY_WATCH"
                return {"action": "SECONDARY_WATCH_ENTER", "reason": "price_confirmation_not_reached_before_expiry", "confirmation": confirmation}
            return {"action": "EXPIRE", "reason": "price_confirmation_not_reached_before_expiry", "confirmation": confirmation}
        _reason = "waiting_price_action_confirmation"
        if gate_blocked:
            _reason = "confirmation_blocked_" + "+".join(gate["reasons"])
        return {"action": "WAIT", "reason": _reason, "confirmation": confirmation}

    # 4) لم يلمس السعر منطقة الدخول بعد إطلاقًا
    if setup.candles_waited >= effective_expiry_candles:
        if Config.SECONDARY_WATCH_ENABLED and setup.status != "SECONDARY_WATCH":
            setup.status = "SECONDARY_WATCH"
            return {"action": "SECONDARY_WATCH_ENTER", "reason": "no_retracement_before_expiry", "confirmation": None}
        return {"action": "EXPIRE", "reason": "no_retracement_before_expiry", "confirmation": None}

    return {"action": "WAIT", "reason": "waiting_retracement", "confirmation": None}

def evaluate_with_catchup(setup, df_15m, **kw) -> dict:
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
    
    result = None
    for ts in newer[:-1]:
        # نقيّم الشموع السابقة الفائتة واحدة تلو الأخرى مع تمرير **kw
        result = evaluate_pending_setup(setup, df_15m.loc[:ts])
        
        # 1. إذا تحقق شرط الدخول على شمعة قديمة، نتجاهله فوراً
        # لمنع الشراء المتأخر بسعر اليوم الحالي المرتفع
        if result["action"] == "TRIGGER":
            continue
            
        # 2. إذا حدث إلغاء (CANCEL) أو انتهاء صلاحية (EXPIRE)، نرجعه فوراً لإنهاء الـ Setup
        if result["action"] != "WAIT":
            return result
            
    # في النهاية نقيّم الشمعة الحالية الأحدث فقط، وعليها فقط يُسمح بتفعيل TRIGGER
    return evaluate_pending_setup(setup, df_15m, **kw)
