"""
config.py
=========
كل معاملات الاستراتيجية في مكان واحد.

مهم جدًا: القيم أدناه (0.10 ATR، 1.5 RVOL، 45-68 RSI، 1.8R ... الخ) هي
"initial hypotheses" كما وصفها النص الأصلي للاستراتيجية، وليست قيمًا مثبتة.
يجب معايرتها لاحقًا عبر Backtest / Walk-Forward / Ablation Test قبل تشغيل
البوت بأموال حقيقية. لا تعتبر هذا البوت "مضمون الربح".
"""

import os
from dotenv import load_dotenv

load_dotenv()


class Config:
    # ------------------------------------------------------------------
    # Telegram / Exchange credentials
    # ------------------------------------------------------------------
    TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
    TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")  # احتياطي (fallback)
    # المعرفات الجديدة للفصل بين الإشارات والحالة
    TELEGRAM_SIGNAL_CHAT_ID = os.getenv("TELEGRAM_SIGNAL_CHAT_ID", "")
    TELEGRAM_STATE_CHAT_ID = os.getenv("TELEGRAM_STATE_CHAT_ID", "")
    
    BINANCE_API_KEY = os.getenv("BINANCE_API_KEY", "")       # اختياري لقراءة بيانات السوق فقط
    BINANCE_API_SECRET = os.getenv("BINANCE_API_SECRET", "")

    STATE_FILE = os.getenv("STATE_FILE", "bot_state.json")
    SCAN_INTERVAL_SECONDS = int(os.getenv("SCAN_INTERVAL_SECONDS", "60"))

    # ------------------------------------------------------------------
    # 0) BTC Market Regime (1H)
    # ------------------------------------------------------------------
    BTC_SYMBOL = "BTC/USDT"
    BTC_EMA_FAST = 50
    BTC_EMA_SLOW = 200
    BTC_RSI_PERIOD = 14
    BTC_RSI_MIN = 40
    BTC_1H_CANDLES = 400          # يكفي لحساب EMA200 + نافذة التقلب

    BTC_EMA_SLOPE_LOOKBACK_BARS = 3     # initial hypothesis -- بدل مقارنة شمعة واحدة فقط
    BTC_EMA_SLOPE_MIN_PCT = 0.0001      # initial hypothesis -- 0.05% كحد أدنى، حتى لا يُحتسب تذبذب ضئيل كـ"هبوط"
    # Volatility regime: percentile of ATR14/Close على آخر N يوم (1H bars)
    VOL_LOOKBACK_DAYS = 30
    VOL_PCTL_LOW = 20
    VOL_PCTL_HIGH = 85

    # Shock detection
    SHOCK_RETURN_ATR_MULT = 2.5      # هبوط 1H بأكثر من 2.5 × (ATR14/Close) (هبوطي فقط)
    SHOCK_RANGE_MULT = 2.5           # range 1H > 2.5 × median range (مع شمعة هابطة وحجم شاذ فقط)
    SHOCK_RANGE_LOOKBACK = 48        # آخر 48 شمعة 1H لحساب median range
    SHOCK_VOL_LOOKBACK = 48
    SHOCK_VOL_ZSCORE_MIN = 2.0
    SHOCK_DOWN_DISPLACEMENT_ATR_MULT = 0.6   # شمعة هابطة كبيرة (نفس معيار الـdisplacement لكن هبوطي)
    SHOCK_BREADTH_DROP_PP = 10.0     # هبوط breadth بأكثر من 10 نقطة مئوية خلال نافذة قصيرة = تدهور
    SHOCK_BREADTH_LOOKBACK_MINUTES = 60   # يُقاس الهبوط من أعلى Breadth خلال هذه النافذة

    # ------------------------------------------------------------------
    # 1) Market Breadth
    # ------------------------------------------------------------------
    BREADTH_EMA_PERIOD = 200          # % من الأصول فوق EMA200 على 4H
    BREADTH_STRONG_MIN = 55.0         # Breadth >= 55% -> سوق قوي
    BREADTH_WEAK_MIN = 40.0           # Breadth < 40% -> سوق ضعيف (يُقبل فقط Score >= BREADTH_WEAK_MIN_SCORE)
    ALLOW_HIGH_RISK_MACRO_SIGNALS = False
    # True = فشل هيكل 4H الخاص بالعملة (htf_bullish_structure) لا يلغي الإشارة، بل تُوسَم HIGH RISK
    # (htf_counter_trend). False = يعود السلوك القديم (بوابة إلزامية).
    ALLOW_COUNTER_HTF_SIGNALS = True
    ALLOW_RECOVERY_MODE = True          # وضع التعافي: يرفع حجب اتجاه BTC البطيء بعد تصحيح حاد إذا استقر السوق
    RECOVERY_MIN_BREADTH_PCT = 55.0     # حد أدنى لاتساع السوق في وضع التعافي
    RECOVERY_BREADTH_REBOUND_PP = 10.0  # ارتداد الـBreadth (نقطة مئوية) عن أدنى قيمة خلال النافذة -- فرضية من سجل 48 ساعة
    RECOVERY_LOOKBACK_HOURS = 24        # نافذة أدنى Breadth
    # ------------------------------------------------------------------
    # 2) Asset Quality
    # ------------------------------------------------------------------
    MIN_QUOTE_VOLUME_24H = 5_000_000     # $10M
    MAX_SPREAD_PCT = 0.10                 # %
    # العملات الرخيصة (سعرها ~0.001): tick واحد وحده قد يساوي ~0.10% فيُرفض السبريد الأدنى الممكن.
    # يُقبل السبريد إن كان tick واحدًا فقط (tick size الحقيقي من Binance) وبشرط ألا يتجاوز هذا الحد.
    MAX_SPREAD_PCT_ONE_TICK = 0.15        # %
    MIN_VOLUME_PERCENTILE = 30
    MAX_EXECUTION_IMPACT_PCT = 0.15       # % (حسب حجم الصفقة المخطط)
    PLANNED_TRADE_USDT = float(os.getenv("PLANNED_TRADE_USDT", "200"))
    BLACKLIST = set()                     # عملات محظورة يدويًا

    # ------------------------------------------------------------------
    # الأسهم/الصناديق المرمّزة (SOXLB وTQQQB وCOINB...): مستبعدة نهائيًا من الفحص والإشارات والصفقات
    # (التركيز على العملات الرقمية فقط). تُطبَّق على universe SMC ومحرك Spot Buy معًا.
    # ------------------------------------------------------------------
    EXCLUDE_TOKENIZED_STOCKS = True
    TOKENIZED_STOCK_BASES = {             # قائمة صريحة (أضف إليها أي رمز جديد)
        "ANTB", "CRCLB", "MSTRB", "NVDAB", "SNDKB", "SOXLB", "SPCXB", "NBISB", "INTCB",
        "EWYB", "COINB", "TQQQB", "BMNRB", "USARB", "BNCB",
    }
    # قاعدة احتياطية للإدراجات الجديدة: أصل ينتهي بـB وطوله 4 أحرف فأكثر يُعدّ سهمًا مرمّزًا،
    # ما لم يكن في TOKENIZED_SUFFIX_ALLOW (عملات رقمية حقيقية تنتهي بـB مثل SHIB).
    TOKENIZED_SUFFIX_HEURISTIC = True
    TOKENIZED_SUFFIX_ALLOW = {"SHIB"}

    @staticmethod
    def is_tokenized_stock(symbol_or_base: str) -> bool:
        """True إن كان الرمز (مثل 'SOXLB/USDT' أو 'SOXLB') سهمًا/صندوقًا مرمّزًا ويجب استبعاده."""
        if not getattr(Config, "EXCLUDE_TOKENIZED_STOCKS", False) or not symbol_or_base:
            return False
        base = str(symbol_or_base).split("/")[0].upper()
        if base in Config.TOKENIZED_SUFFIX_ALLOW:
            return False
        if base in Config.TOKENIZED_STOCK_BASES:
            return True
        return bool(Config.TOKENIZED_SUFFIX_HEURISTIC and len(base) >= 4 and base.endswith("B"))
    MIN_LISTING_AGE_DAYS = 30             # لتجنب "newly listed"
    ASSET_VOLUME_HISTORY_DAYS = 30        # لحساب percentile الحجم اليومي

    # ------------------------------------------------------------------
    # 3) 4H HTF Bias
    # ------------------------------------------------------------------
    HTF_EMA_FAST = 50
    HTF_EMA_SLOW = 200
    HTF_RSI_PERIOD = 14
    HTF_RSI_MIN = 45
    HTF_RSI_MAX = 68
    HTF_4H_CANDLES = 300

    # ------------------------------------------------------------------
    # 4) Liquidity Sweep (15M)
    # ------------------------------------------------------------------
    SWEEP_SWING_LOOKBACK = 40       
    SWEEP_SWING_LEFT = 3
    SWEEP_SWING_RIGHT = 3
    SWEEP_MIN_ATR = 0.20
    SWEEP_MAX_ATR = 1.0               # حد بنيوي أولي (يُضبط بالـbacktest)
    SWEEP_RECENCY_CANDLES = 8   # لا نقبل sweep قديم أكثر من هذا العدد من الشموع 
    SWEEP_RECLAIM_BUFFER_ATR = 0.05           # ✅ هامش الإغلاق فوق القاع
    SWEEP_MAX_PIVOT_AGE_CANDLES = 30           
    SWEEP_MIN_PROMINENCE_ATR = 0.35   # جديد: أقل بروز مطلوب للقاع عن أقرب قمة محلية
    
    # ------------------------------------------------------------------
    # 5) Displacement
    # ------------------------------------------------------------------
    DISPLACEMENT_MAX_CANDLES = 5      
    DISPLACEMENT_MIN_BODY_ATR = 0.60
    MINOR_SWING_LOOKBACK = 5         

    # ------------------------------------------------------------------
    # 6) Volume Confirmation (Adaptive RVOL)
    # ------------------------------------------------------------------
    RVOL_MIN = 1.5
    RVOL_STRONG = 2.0
    RVOL_LOOKBACK_DAYS = 20
    BAR_MINUTES_15M = 15

   
    # ------------------------------------------------------------------
    # 7-8) منطقة الدخول (Entry Zone) -- سلسلة أولوية بدل الاعتماد على FVG فقط
    # ------------------------------------------------------------------
    # بعد كل Sweep+Displacement صالح، تُجرَّب مناطق الدخول بهذا الترتيب، وتُستخدم
    # أول منطقة "طازجة" (fresh) تُوجد -- لا صفقات متعددة متضاربة على نفس الحدث:
    #   1) FVG (Fair Value Gap)      -- الأفضل عادة عند توفرها
    #   2) Order Block                -- آخر شمعة هابطة قبل الـdisplacement مباشرة
    #   3) OTE (Optimal Trade Entry)  -- نطاق فيبوناتشي 61.8%-79%، fallback هندسي
    #      أخير لا يعتمد على تشكّل فجوة سعرية أو Order Block، فيُغطي حالات
    #      Sweep+Displacement صحيحة كانت ستُفقَد سابقًا لعدم وجود FVG.
    FVG_MIN_HEIGHT_ATR = 0.45
    ENTRY_ZONE_RATIO = 0.50     # نسبة الدخول داخل المنطقة المُختارة (FVG/OB)، 50% افتراضيًا
    OB_LOOKBACK = 5                   # أقصى عدد شموع للبحث للخلف عن آخر شمعة هابطة قبل الـdisplacement
    OTE_FIB_DEEP = 0.79               # الحد الأدنى لمنطقة الـOTE (79% ارتداد)
    OTE_FIB_SHALLOW = 0.62            # عدّل القيمة القديمة 0.618 -> 0.62 (مطابق للمواصفات)
    OTE_FIB_SWEET = 0.705             # جديد: نقطة الدخول المثالية
    OTE_SWING_CONFIRM_CLOSES = 2      # جديد: إغلاقان متتاليان تحت القمة لتأكيدها
    OTE_REQUIRE_CONFLUENCE = True     # جديد: اشتراط تقاطع مع FVG/OB/Breaker
    OTE_USE_KILLZONES = True          # جديد: يُطبَّق على صفقات OTE فقط
    OTE_KILLZONES = [(2, 5), (7, 10), (10, 12)]   # توقيت نيويورك
    OTE_CONFLUENCE_BONUS = 0.20   # initial hypothesis -- مكافأة OTE عند التوافق مع FVG/OB/Breaker
    OB_MIN_BODY_ATR = 0.25   # initial hypothesis -- يحتاج معايرة عبر backtest
    OB_ISOLATION_WINDOW = 5   # initial hypothesis -- يحتاج معايرة عبر backtest
    SETUP_EXPIRY_CANDLES = 12         # 6-8 شموع بدون retracement -> expired
    ZONE_BREAK_WINDOW_CANDLES = 12
    CANCEL_ON_FULL_CLOSE_BELOW_FVG = True   # الاسم أُبقي للتوافق؛ يُطبَّق الآن على أي نوع منطقة دخول
    CANCEL_ON_SWEEP_LOW_INVALIDATED = True
    ZONE_TOUCH_RATIO = 0.50           # 1.0 = أي لمس للمنطقة، 0.5 = الوصول للمنتصف (القديم)
    CANCEL_ZONE_BUFFER_ATR = 0.15    # هامش تسامح للإغلاق تحت الحد السفلي
    CANCEL_ON_SL_WICK_BREACH = True  # إلغاء إن لمس ذيل أي شمعة مستوى الستوب
    FVG_MIN_HEIGHT_PCT = 0.70  # الحد الأدنى لارتفاع الفجوة كنسبة مئوية (مثلاً 0.83%)
    IMBALANCE_MIN_HEIGHT_ATR = 0.20   # 0.0 = أي حجم فجوة يكفي كدليل اندفاع لتأكيد OB/Breaker (سلوكك الحالي المطلوب)
    # === الشروط الجديدة لتصفية الفجوات وضمان قوة التفعيل ===
    # FVG_MAX_PENETRATION_RATIO = 0.80      # إلغاء الفجوة فوراً إذا تم اختراق أكثر من 80% من عمقها (بالذيل أو الجسم)
    TRIGGER_REQUIRE_CLOSE_ABOVE_MID = True # اشتراط إغلاق شمعة الدخول فوق منتصف الفجوة (fvg_mid)
    FVG_FRESHNESS_BASIS = "fully_filled"  # "touched" (الأكثر تحفظًا، القديم) | "ce_tested" | "fully_filled" (يسمح بأي لمس لم يُغلق تحت حافة الفجوة السفلية بالكامل)
    OB_REQUIRE_FVG_CONFLUENCE = True   # initial hypothesis -- اشتراط فجوة سعرية حقيقية (حتى لو غير طازجة) لصحة الـOB، بعد حادثة BCH

    BREAKER_LOOKBACK = 8          # initial hypothesis -- نافذة البحث للخلف من swing_idx
    BREAKER_MIN_BODY_ATR = 0.15   # نفس فلسفة OB_MIN_BODY_ATR
    BREAKER_ISOLATION_WINDOW = 5  # نفس فلسفة OB_ISOLATION_WINDOW
    BREAKER_REQUIRE_FVG_CONFLUENCE = True   # initial hypothesis -- نفس فلسفة OB، عند break_idx لا displacement_idx
    # ── Breaker Block (المنطق الجديد) ──
    BREAKER_H1_BACKTRACK = 5            # كم شمعة نرجع من H1 لإيجاد آخر شمعة صاعدة
    BREAKER_ZONE_LOW_MODE = "low"       # "low" = أدنى الشمعة | "close" = إغلاقها
    BREAKER_MAX_BARS_TO_BREAK = 40      # أقصى عدد شموع بين الـ Sweep والكسر
    BREAKER_BREAK_MIN_BODY_ATR = 0.6    # حد أدنى لجسم شمعة الكسر (0 = تعطيل)
    BREAKER_FVG_MAX_DIST_ATR = 1.0      # أقصى بعد للـ FVG عن المنطقة بوحدة ATR
    
    # ------------------------------------------------------------------
    # 9) Final (momentum) confirmation
    # ------------------------------------------------------------------
    # ملاحظة: RSI/EMA مؤشرات متأخرة (lagging) -- تلتقط بداية الموجة الصاعدة
    # بعد فوات جزء منها لأنها تعتمد على متوسطات لأسعار سابقة. لذلك لم تعد
    # تُستخدم كشرط تفعيل (Trigger) في entry_engine.py، بل فقط كمكوّن تسجيل
    # ثانوي خفيف الوزن ضمن Quality Score (انظر scoring.py: score_momentum).
    # تُبقى القيم أدناه لهذا الغرض الثانوي فقط.
    CONFIRM_RSI_MIN = 40
    CONFIRM_RSI_MUST_RISE = True
    CONFIRM_EMA_FAST = 9
    CONFIRM_EMA_SLOW = 21
 
    # === تأكيد الدخول الفعلي (Price Action) بدل RSI/EMA ===
    # بمجرد لمس منطقة الدخول (50% من الـFVG)، يُفعَّل الدخول عند تحقق أي من
    # الشرطين التاليين (OR وليس AND) -- كلاهما يعتمد على بنية السعر مباشرة
    # فلا يحمل تأخير المؤشرات المشتقة، ويُفحصان على نفس الشمعة التي لمست
    # منطقة الدخول (تأكيد فوري ممكن)، أو أي شمعة تالية حتى انتهاء الصلاحية.
    #
    # 1) Rejection Wick: ذيل سفلي طويل + إغلاق في الجزء العلوي من الشمعة
    #    (رفض فوري للسعر عند منطقة الدخول، في نفس لحظة اللمس).
    REJECTION_WICK_MIN_RATIO = 0.40       # الذيل السفلي >= 40% من مدى الشمعة
    REJECTION_CLOSE_POSITION_MIN = 0.60   # الإغلاق يقع في أعلى 40% من مدى الشمعة
    #
    # 2) Micro Market Structure Shift (MSS): كسر أعلى قمة محلية جدًا خلال آخر
    #    MICRO_MSS_LOOKBACK شمعة فقط (نافذة أصغر بكثير من MINOR_SWING_LOOKBACK
    #    المستخدمة في الـdisplacement) -- يلتقط بداية الانعكاس داخل منطقة
    #    الـFVG نفسها دون انتظار تراكم بيانات مؤشر.
    MICRO_MSS_LOOKBACK = 4
    ZONE_RECLAIM_CONFIRM_ENABLED = True
    #
    # 3) CVD / Delta الفوري: انعكاس ضغط الشراء الحقيقي على نفس الشمعة التي
    #    لمست منطقة الدخول، عبر Taker Buy/Sell Volume (من raw klines لـBinance
    #    -- انظر exchange_client.fetch_last_candle_delta) بدل تقدير حجم عام.
    #    delta_ratio = (taker_buy - taker_sell) / total_volume، من -1 إلى 1.
    #    قيمة أولية متحفظة تتطلب معايرة عبر backtest كبقية المعاملات.
    CVD_DELTA_RATIO_MIN = 0.15

    # ------------------------------------------------------------------
    # 10) Stop Loss
    # ------------------------------------------------------------------
    SL_BUFFER_ATR_MULT = 0.30

    # ------------------------------------------------------------------
    # 11) Profit Target / Net RR
    # ------------------------------------------------------------------
    OPPOSING_LIQUIDITY_LOOKBACK = 80   # عدد الشموع (4H) للبحث عن أقرب مقاومة/سيولة معاكسة
    TAKER_FEE_PCT = 0.10               # % لكل جهة (رسوم Binance الافتراضية بدون خصومات)
    ESTIMATED_SLIPPAGE_PCT = 0.05      # % تقديري إضافي بخلاف الـspread/impact المحسوبين فعليًا
    MIN_NET_RR = 1.20
    MIN_BLENDED_NET_RR = 1.33   # عتبة الـRR المرجّح (Blended)، أقل من MIN_NET_RR لأنه يشمل TP1 -- يُعاير بالـbacktest
    OPPOSING_LIQUIDITY_MIN_PROMINENCE_ATR = 0.5
    TP2_MIN_R = 2.0              # أقرب قمة بنيوية تعطي على الأقل 2R إجمالي
    TP2_FALLBACK_R = 2.5         # إن لم توجد قمة مناسبة: الهدف = الدخول + 2.5R
    # False = اتساع السوق الضعيف/المتوسط لا يرفض الإشارة: تُقبل بوسم HIGH RISK (breadth_weak) ويبقى تقييمها
    # معتمدًا على الشروط الأساسية (SCORE_INVALID_MAX وEV وبقية البوابات). True = تُفعَّل حدود النتيجة أدناه.
    ENFORCE_BREADTH_SCORE_GATE = False
    BREADTH_MEDIUM_MIN_SCORE = 70   # عند Breadth متوسط يكفي Score >= 70 بدل 80
    BREADTH_WEAK_MIN_SCORE = 75     # عند Breadth ضعيف (< BREADTH_WEAK_MIN) يُشترط Score >= 75
    # === منطق الأهداف/الوقف الموحّد لكل مناطق الدخول ===
    USE_FIB_TARGETS = True                                  # False = الرجوع للمنطق القديم (1R + سيولة 4H، بلا TP3)
    FIB_TARGETS_ZONES = {"FVG", "OB", "BREAKER", "OTE"}     # اجعلها {"OTE"} لحصرها في OTE فقط
    TP2_EXT = 0.27                                          # امتداد TP2 فوق قمة الموجة
    TP3_EXT = 0.62                                          # امتداد TP3 فوق قمة الموجة
    TP3_MIN_GAP_R = 1.0                                     # أقل مسافة بين TP2 وTP3 بوحدة R
    TP1_CLOSE_PCT_FIB = 50.0                                # نسبة الإغلاق عند TP1 في المنطق الجديد
    SL_MODE = "ATR"                                         # "ATR" (الحالي) | "FIB" | "HYBRID"
    SL_FIB_EXT = 0.05                                       # هامش 5% من طول الساق (لـFIB/HYBRID)
    # ------------------------------------------------------------------
    # 12) Expected Value (من سجل الأداء التاريخي/الـbacktest)
    # ------------------------------------------------------------------
    HIST_WIN_PROBABILITY = 0.42
    HIST_AVG_WIN_R = 2.0
    EV_USE_SCORE_PWIN = True   # False = الرجوع لـHIST_WIN_PROBABILITY الثابت
    PWIN_BASE = 0.42           # احتمال الفوز عند Score=50 (مطابق للتاريخي الحالي)
    PWIN_DELTA = 0.30          # الزيادة عند Score=100 (Score=85 -> ~0.525)
    PWIN_MIN = 0.30
    PWIN_MAX = 0.65            # initial hypothesis -- يجب معايرتها بالـbacktest
    HIST_AVG_LOSS_R = 1.0
    REQUIRE_POSITIVE_EV = False

    # ------------------------------------------------------------------
    # 13) Trade Management
    # ------------------------------------------------------------------
    TP1_R_MULTIPLE = 1.0
    TP1_CLOSE_PCT = 35.0               # إغلاق 30-40%، القيمة الوسطى افتراضيًا
    # خيارات BE: "IMMEDIATE" (فور TP1) / "STRUCTURE_CONFIRM" (غير مُنفّذ بعد،
    # يتطلب منطق تأكيد بنية إضافي) / "NONE" (بدون نقل SL)
    BREAKEVEN_MODE = "IMMEDIATE"

    # ------------------------------------------------------------------
    # 14) Signal Scoring
    # ------------------------------------------------------------------
    SCORE_WEIGHTS = {
        "market_regime": 20,
        "htf_trend": 20,
        "liquidity_sweep": 15,
        "displacement": 15,
        "entry_zone_quality": 10,
        "volume": 10,
        "momentum": 5,
        "execution_quality": 5,
        "execution_quality": 5,
        "key_level": 6,
    }
    ZONE_TYPE_BASE_QUALITY = {"FVG": 0.70, "OB": 0.65, "BREAKER": 0.60, "OTE": 0.50}   # initial hypothesis
    ZONE_SIZE_BONUS_MAX = 0.30   # مكافأة الحجم القصوى فوق القاعدة (لغير OTE)
    # الحد الأدنى لتقييم إشارات SMC فقط (محرك Spot Buy له تقييمه الخاص ولا يتأثر). أقل منه تُرفض الإشارة.
    SMC_MIN_SCORE = 70
    SCORE_INVALID_MAX = 55
    SCORE_WEAK_MAX = 70
    SCORE_MODERATE_MAX = 80
    SCORE_STRONG_MAX = 90
    # >= 90 -> PREMIUM

    # ------------------------------------------------------------------
    # Signal cooldown (لتجنب تكرار نفس الإشارة على نفس العملة)
    # ------------------------------------------------------------------
    SIGNAL_COOLDOWN_MINUTES = 240
    EXPIRED_SETUP_REDETECT_COOLDOWN_MINUTES = 60   # initial hypothesis -- يمنع إعادة إعلان نفس حدث Sweep فور انتهاء صلاحيته
    SECONDARY_WATCH_ENABLED = True
    SECONDARY_WATCH_EXPIRY_CANDLES = 48   # initial hypothesis -- نافذة إضافية (~12 ساعة على 15m) بعد انتهاء SETUP_EXPIRY_CANDLES قبل الحذف النهائي
    # عملات مستقرة/مربوطة بعملات ورقية: تُستبعد من universe (تُشوّه الـBreadth ولا معنى لتحليل Sweep عليها)
    EXCLUDED_BASE_ASSETS = {"USDC", "FDUSD", "TUSD", "USDP", "DAI", "USDE", "USD1", "RLUSD", "EUR", "AEUR"}
    VOL_LOW_IS_HARD_GATE = False   # False: التقلب المنخفض لا يمنع البحث (يُعاقَب في الـScore فقط)
    CONFIRM_REQUIRE_BULLISH_CANDLE = True   # شمعة التأكيد يجب أن تكون خضراء (close > open)
    MAX_CHASE_ATR = 0.30                    # أقصى ابتعاد لإغلاق التأكيد فوق الحد العلوي للمنطقة (بوحدة ATR)
    CONFIRM_ZONE_PROXIMITY_CANDLES = 3   # يجب أن تكون إحدى آخر N شموع (بما فيها شمعة التأكيد) قد لمست المنطقة
    ZONE_BREAK_GRACE_ENABLED = True
    BREAKDOWN_RECLAIM_VOLUME_MULT = 1.5
    BREAKDOWN_RECLAIM_BUFFER_ATR = 0.03
    BREAKDOWN_RECLAIM_REQUIRE_MID = True
    BREAKDOWN_RECLAIM_VOLUME_LOOKBACK = 20
    # === Key Levels (المرحلة 1) ===
    KEY_LEVELS_ENABLED = True
    KEY_LEVELS_TTL_HOURS = 6                 # أقصى عمر للمستويات (وتُبطَل عند تغيّر اليوم UTC)
    KEY_LEVELS_REFRESH_PER_CYCLE = 6         # عدد الرموز المحدَّثة كل دورة (3 طلبات لكل رمز)
    KEY_LEVELS_1D_CANDLES = 200
    KEY_LEVELS_1W_CANDLES = 200
    KEY_LEVELS_1M_CANDLES = 1000
    KEY_LEVELS_CLUSTER_TOL_PCT = 0.40
    KEY_LEVELS_MIN_TOUCHES_SR = 2
    ATH_ATL_MIN_MONTHS = 6                   # لا يُعتبر "تاريخي" إلا بعد 6 أشهر تداول على الأقل
    KEY_LEVEL_NEAR_ATR = 0.5                 # نافذة القرب أسفل قاع الـSweep/المنطقة (بوحدة ATR)
    LEVEL_ALERT_BAND_PCT = 0.50              # "وصل" = ضمن 0.5% من المستوى
    LEVEL_ALERT_BEYOND_PCT = 1.5             # أو تجاوزه حتى 1.5%
    LEVEL_ALERT_COOLDOWN_HOURS = 12
    LEVEL_ALERTS_MAX_PER_CYCLE = 5
    # === المرحلة 2: Sweep المستويات الكبيرة ===
    KEY_LEVEL_SWEEP_ENABLED = True
    KEY_LEVEL_SWEEP_LABELS = {"ATL", "PML", "PWL", "PDL", "W_SUP", "W_LOW", "D_SUP"}
    KEY_LEVEL_SWEEP_MAX_ATR = 1.5          # أقصى عمق اختراق (أوسع من 1.0 الخاص بالـSwing لأن سيولة الفريمات الكبيرة أعمق)
    KEY_LEVEL_SWEEP_PRIOR_CANDLES = 8      # المستوى لا يجوز أن يكون مكسورًا بإغلاق قبل الـSweep
    HIST_LOW_TOL_PCT = 1.0                 # "قاع تاريخي" = ضمن 1% فوق ATL أو دونه
    
    LEVEL_ALERT_LABELS = {"ATH", "ATL", "PWH", "PWL", "PMH", "PML"}
    SL_BREACH_RECOVERY_ENABLED = True       # بدل إلغاء فوري عند كسر الستوب/قاع الـSweep
    SL_BREACH_MAX_DEPTH_ATR = 1.5           # أقصى عمق تحت الستوب القديم (بالـATR)، أعمق = انهيار -> إلغاء
    SL_BREACH_MAX_RISK_MULT = 2.0           # أقصى توسّع للمخاطرة بعد نقل الستوب
    SL_BREACH_REQUIRE_VOLUME_RECLAIM = True # بعد الاختراق: استعادة بحجم فقط
    # === المرحلة 3: الانعكاس بعد هبوط حاد (HIGH RISK) -- فرضيات مبدئية تحتاج معايرة ===
    REVERSAL_ENABLED = True
    REVERSAL_DROP_LOOKBACK = 32            # نافذة الهبوط: 32 شمعة 15M = 8 ساعات
    REVERSAL_MIN_DROP_ATR = 6.0            # من أعلى قمة بالنافذة حتى قاع الذيل
    REVERSAL_MIN_PRIOR_DROP_ATR = 3.0      # الهبوط يجب أن يسبق شمعة الرفض
    REVERSAL_LOCAL_LOW_CANDLES = 8
    REVERSAL_MIN_WICK_RATIO = 0.50
    REVERSAL_MIN_WICK_ATR = 1.0
    REVERSAL_MIN_CLOSE_POSITION = 0.50
    REVERSAL_VOLUME_LOOKBACK = 96
    REVERSAL_MIN_VOLUME_RATIO = 2.0
    REVERSAL_SL_BUFFER_ATR = 0.30
    REVERSAL_MAX_RISK_PCT = 5.0            # أقصى مخاطرة (نسبة الدخول-الوقف من الدخول)
    REVERSAL_TP1_RETR = 0.382
    REVERSAL_TP2_RETR = 0.50
    REVERSAL_TP3_RETR = 0.618
    BEARISH_OK_IF_CLOSE_ABOVE_ZONE = True    # شمعة حمراء تُقبل إن لمست المنطقة وأغلقت فوق حدها العلوي كاملًا
    CHASE_BLOCKS_CONFIRMATION = False        # False: ابتعاد السعر لا يحجب التأكيد (الإشارة تحمل سعر دخول Limit)
    SIGNAL_ENTRY_ZONE_RATIO = 0.75           # سعر الدخول في الإشارة: 75% من عرض المنطقة (0.5 = المنتصف، 1.0 = السقف)
    SL_BREACH_ALLOW_FULL_RECLAIM = True      # بعد اختراق الستوب: الاستعادة الكاملة فوق سقف المنطقة تكفي بدل الحجم فقط
    SIGNAL_UNFILLED_EXPIRY_HOURS = 24    # انتهاء صلاحية إشارة Limit لم يُلمس دخولها (0 = بلا انتهاء)
    LEVEL_ALERT_DIRECTIONAL = True          # القمة: تنبيه عند الصعود إليها | القاع: عند الهبوط إليه
    LEVEL_ALERT_DIRECTION_MINUTES = 30      # نافذة قياس الاتجاه (مقارنة بسعر قبل ~30 دقيقة)
    LEVEL_ALERT_MIN_HISTORY_MINUTES = 10    # أقل تاريخ أسعار لازم قبل أول تنبيه لرمز
    LEVEL_ALERT_MIN_MOVE_PCT = 0.10         # أقل حركة (%) نحو المستوى ليُعتبر الاقتراب فعليًا


# ======================================================================
# إعدادات محرك Spot Buy Only المستقل (buy_strategy/)
# ======================================================================
# منفصلة تمامًا عن class Config أعلاه: لا تغيير على أي إعداد SMC.
# كل القيم "initial hypotheses" قابلة للتعديل ولا تُعتبر مُعايرة -- يجب Backtest/Paper قبل أي اعتماد.
class BuyConfig:
    ENABLED = os.getenv("BUY_ENGINE_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")

    # ---------------- رأس المال والمخاطرة (إعدادات أولية) ----------------
    CAPITAL_USDT = float(os.getenv("BUY_CAPITAL_USDT", "500"))
    RISK_PER_TRADE_PCT = 0.5            # 0.5% = 2.5 USDT على 500
    MAX_DAILY_LOSS_PCT = 1.0            # 5 USDT
    MAX_WEEKLY_LOSS_PCT = 2.5           # 12.5 USDT
    MAX_OPEN_TRADES = 2
    MAX_SIGNALS_PER_DAY = 3
    MIN_CASH_RESERVE_PCT = 30.0         # جزء من الرصيد يبقى نقدًا ولا يدخل في أي صفقة
    MAX_POSITION_PCT = 40.0             # سقف قيمة المركز الواحد كنسبة من رأس المال
    MIN_NOTIONAL_USDT = 10.0            # أقل قيمة أمر عملية (تقديري، يُراجع مع قيود Binance الفعلية للرمز)
    FEE_PCT = 0.10                      # % لكل جهة
    SLIPPAGE_PCT = 0.05                 # % تقديري لكل جهة

    # ---------------- الأهداف والوقف ----------------
    MIN_RR = 2.0                        # العائد/المخاطرة محسوب إلى TP2
    MIN_TP1_R = 1.0                     # أقل مسافة لـTP1 بوحدة R
    TP1_CLOSE_PCT = 50.0                # نسبة الإغلاق عند TP1 (لحساب النتائج التقديرية فقط)
    SL_BUFFER_ATR1H = 0.15              # هامش تحت مستوى الإبطال (بوحدة ATR 1H)
    MIN_STOP_PCT = 0.30                 # أقرب وقف مسموح (% من الدخول)
    MAX_STOP_PCT = 6.0                  # أبعد وقف مسموح
    MIN_STOP_ATR15 = 1.0                # الوقف يجب ألا يقل عن هذا العدد من ATR 15M (ضوضاء)
    MAX_ENTRY_DRIFT_ATR15 = 1.0         # قبل الإرسال: ابتعاد السعر الحالي فوق الدخول أكثر من هذا يلغي الإشارة

    # ---------------- التقييم ----------------
    GRADE_A_MIN = 80
    GRADE_B_MIN = 70                    # الحد الأدنى للإرسال (قابل للضبط)
    MIN_SCORE = GRADE_B_MIN
    SCORE_WEIGHTS = {
        # كل مجموع = 100. المفاتيح: regime, structure, momentum, volume, rel_strength, zone, liquidity
        "CAPITULATION_REVERSAL": {"regime": 10, "structure": 25, "momentum": 15, "volume": 20, "rel_strength": 5,  "zone": 15, "liquidity": 10},
        "BEAR_RELIEF_RALLY":     {"regime": 15, "structure": 20, "momentum": 20, "volume": 10, "rel_strength": 10, "zone": 15, "liquidity": 10},
        "RS_BREAKOUT":           {"regime": 10, "structure": 20, "momentum": 10, "volume": 15, "rel_strength": 25, "zone": 10, "liquidity": 10},
        "RANGE_REBOUND":         {"regime": 15, "structure": 20, "momentum": 15, "volume": 10, "rel_strength": 5,  "zone": 25, "liquidity": 10},
    }

    # ---------------- منع التكرار ----------------
    COOLDOWN_MINUTES = {
        "CAPITULATION_REVERSAL": 360, "BEAR_RELIEF_RALLY": 240,
        "RS_BREAKOUT": 240, "RANGE_REBOUND": 240,
    }
    SIGNAL_ID_TTL_HOURS = 72

    # ---------------- السيولة والسبريد ----------------
    MIN_QUOTE_VOLUME_24H = Config.MIN_QUOTE_VOLUME_24H   # نفس حد universe في SMC افتراضيًا (قابل للتغيير هنا)
    MAX_SPREAD_PCT = 0.15
    # يُضاف إلى قائمة الاستبعاد الموجودة في SMC (EXCLUDED_BASE_ASSETS) بدل تكرارها: مغلّفة/ذهب/مستقرات إضافية
    EXCLUDED_BASES = set(getattr(Config, "EXCLUDED_BASE_ASSETS", set())) | {"USDT", "BUSD", "PAXG", "XAUT", "WBTC", "WBETH"}
    LEVERAGED_SUFFIXES = ("UP", "DOWN", "BULL", "BEAR")

    # ---------------- البيانات ----------------
    FETCH_15M = 200
    FETCH_1H = 200
    MIN_15M = 80
    MIN_1H = 120
    MIN_4H = 60
    MAX_SYMBOLS_PER_CYCLE = 15          # سقف الرموز المفحوصة في الدورة الواحدة (حماية حدود API)
    H1_REFETCH_MIN_SECONDS = 60
    ERROR_BACKOFF_SECONDS = 300

    # ---------------- حالة السوق (BTC) ----------------
    REGIME_MIN_1H = 100
    REGIME_MIN_4H = 60
    CRASH_DROP_4H_PCT = 3.0             # هبوط BTC خلال 4 شموع 1H
    CRASH_RANGE_ATR = 2.5               # شمعة 1H هابطة بمدى > 2.5 ATR
    CRASH_VOL_RATIO = 2.0
    CRASH_LOOKBACK_BARS = 24            # نافذة البحث عن حدث الانهيار
    RECOVERY_MIN_BOUNCE_PCT = 1.0       # ارتداد عن قاع 24 ساعة
    RECOVERY_MIN_DRAWDOWN_PCT = 4.0     # تراجع من قمة 48 ساعة ليُعد ما بعده "تعافيًا"
    HIGHVOL_PCTILE = 92.0
    HIGHVOL_WINDOW = 200
    TREND_ER_MIN = 0.30
    RANGE_ER_WINDOW = 48
    BREADTH_BULL_MIN = 55.0
    BREADTH_BEAR_MAX = 40.0
    ALLOWED_BY_REGIME = {
        "BULLISH":         ("RS_BREAKOUT", "CAPITULATION_REVERSAL"),
        "BEARISH":         ("BEAR_RELIEF_RALLY", "CAPITULATION_REVERSAL"),
        "RANGE":           ("RANGE_REBOUND", "RS_BREAKOUT"),
        "HIGH_VOLATILITY": ("CAPITULATION_REVERSAL",),
        "CRASH":           ("CAPITULATION_REVERSAL",),
        "RECOVERY":        ("CAPITULATION_REVERSAL", "RS_BREAKOUT"),
        "UNKNOWN":         (),
    }
    STRATEGY_ENABLED = {
        "CAPITULATION_REVERSAL": True, "BEAR_RELIEF_RALLY": True,
        "RS_BREAKOUT": True, "RANGE_REBOUND": True,
    }

    # ---------------- 1) Capitulation Reversal ----------------
    CAP_CLIMAX_LOOKBACK_1H = 6          # شمعة الذروة ضمن آخر N شمعة 1H مغلقة
    CAP_DROP_WINDOW_1H = 24
    CAP_MIN_DROP_ATR = 4.0              # الهبوط من أعلى النافذة إلى قاع الذروة بوحدة ATR 1H
    CAP_MIN_VOL_RATIO = 2.0
    CAP_STRICT_VOL_RATIO = 3.0          # عند انهيار BTC/تقلب عالٍ
    CAP_SUPPORT_TOL_ATR = 0.5
    CAP_MIN_WICK_RATIO = 0.40
    CAP_LOWER_LOW_TOL_ATR = 0.10
    CAP_MICRO_LOOKBACK_15M = 8
    CAP_MAX_BOUNCE_ATR = 3.0            # لا مطاردة: بعد القاع بأكثر من 3 ATR 1H لا دخول

    # ---------------- 2) Bear Market Relief Rally ----------------
    RELIEF_LOW_WINDOW_1H = 24
    RELIEF_MIN_BARS_SINCE_LOW = 3       # القاع المحلي ثابت منذ ≥3 شموع (لا هبوط مستمر)
    RELIEF_RSI_MIN = 38.0
    RELIEF_BREAKOUT_LOOKBACK_15M = 12
    RELIEF_MIN_VOL_RATIO_15M = 1.2
    RELIEF_RESISTANCE_LOOKBACK_1H = 72
    RELIEF_MAX_BOUNCE_ATR = 3.0
    RELIEF_LOWER_LOW_TOL_ATR = 0.10
    RELIEF_DEFENDED_WICK = 0.30
    RELIEF_DEFENDED_LIFT_ATR = 0.15

    # ---------------- 3) Relative Strength Breakout ----------------
    RS_MIN_24H = 1.0                    # نقاط مئوية فوق BTC خلال 24H
    RS_MIN_4H = 0.0
    RS_MIN_1H = -0.5
    RS_BASE_LOOKBACK_1H = 48
    RS_BREAK_RECENCY_1H = 6
    RS_MIN_VOL_RATIO = 1.3
    RS_MIN_RES_TOUCHES = 2
    RS_RES_TOL_ATR = 0.30
    RS_BREAK_MIN_CLOSE_ATR = 0.10
    RS_RETEST_TOL_ATR = 0.30
    RS_HOLD_TOL_ATR = 0.20
    RS_MAX_CHASE_ATR = 0.50             # بدون إعادة اختبار
    RS_MAX_CHASE_RETEST_ATR = 1.00      # بعد إعادة اختبار ناجحة

    # ---------------- 4) Volatility Range Rebound ----------------
    RANGE_LOOKBACK_1H = 48
    RANGE_MIN_HEIGHT_ATR = 3.0
    RANGE_MAX_HEIGHT_ATR = 12.0
    RANGE_MIN_TOUCHES = 2
    RANGE_TOUCH_TOL_ATR = 0.40
    RANGE_ENTRY_ZONE = 0.25             # الدخول فقط في الربع السفلي من النطاق
    RANGE_BREAK_TOL_ATR = 0.30
    RANGE_MAX_ER = 0.35
    RANGE_MIN_VOL_RATIO_15M = 1.0
