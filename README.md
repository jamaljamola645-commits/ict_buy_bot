# ICT Buy Algorithm Bot

تحويل كامل لمواصفة الاستراتيجية (استراتيجية BUY فقط) الواردة في `strategy.txt` إلى
بوت تداول Python حي، يراقب أزواج USDT على Binance ويُرسل إشارات شراء عبر Telegram
عند تحقق **كل** الشروط الإلزامية (Hard Gates) بالترتيب المحدد في النص الأصلي:

```
Market Regime → Asset Quality → HTF Bias → Liquidity Sweep → Displacement
→ FVG Retracement → Confirmation → Trade Economics → Execution
```

## ⚠️ تنبيه مهم قبل أي شيء

النص الأصلي للاستراتيجية يقول صراحة إنها **"research specification" غير مُثبتة
الربحية بعد**، وأن كل القيم (0.10 ATR، 1.5 RVOL، 45-68 RSI، 1.8R... إلخ) هي
"initial hypotheses" يجب معايرتها عبر:

```
Historical Backtest → Transaction Costs → Walk-Forward Validation
→ Out-of-Sample Test → Parameter Sensitivity → Ablation Test
```

هذا البوت هو **تنفيذ هندسي دقيق** للمواصفة كما وردت — وليس أداة تداول مضمونة
الربح، وأنا لست مستشارًا ماليًا. لا تُشغّله على حساب حقيقي قبل backtest حقيقي
على بيانات تاريخية لعملات محددة، مع محاكاة التكاليف الفعلية.

## بنية المشروع

| الملف | الطبقة المسؤول عنها |
|---|---|
| `config.py` | كل المعاملات القابلة للضبط (thresholds) في مكان واحد |
| `indicators.py` | EMA, RSI, ATR, Adaptive RVOL, Swing Highs/Lows, Percentile |
| `market_regime.py` | الطبقة 0: اتجاه BTC + نظام التقلب + كشف الصدمة (Shock) |
| `market_breadth.py` | الطبقة 1: % الأصول فوق EMA200 على 4H |
| `asset_quality.py` | الطبقة 2: السيولة، الـSpread، العمق (Depth/Execution Impact) |
| `htf_bias.py` | الطبقة 3: تحيز 4H (الاتجاه = Hard Gate، RSI = تسجيل فقط) |
| `liquidity_sweep.py` | الطبقة 4: اكتشاف Liquidity Sweep على 15M |
| `displacement.py` | الطبقة 5: تأكيد الـDisplacement بعد الـSweep |
| `fvg.py` | الطبقة 7: اكتشاف Fresh Bullish FVG |
| `entry_engine.py` | الطبقة 8-9: تتبع الـPending Setup (retracement/إلغاء/انتهاء صلاحية) |
| `risk_engine.py` | الطبقات 10-12: SL، هدف الربح (سيولة معاكسة)، Net RR، Expected Value |
| `scoring.py` | الطبقة 14: Hard Gates + Quality Score (0-100) |
| `signal_engine.py` | المنسّق: يربط كل الطبقات ويبني الإشارة النهائية |
| `state_store.py` | حفظ حالة الـpending setups وcooldown الإشارات (JSON) |
| `exchange_client.py` | غلاف Binance عبر ccxt (شموع، دفتر أوامر، تيكرز) |
| `telegram_notifier.py` | تنسيق وإرسال الإشارات إلى Telegram |
| `main.py` | حلقة التشغيل الحية الكاملة |
| `test_pipeline.py` | اختبار تكاملي ببيانات صناعية — **شغّله أولًا للتأكد من عمل كل شيء** |

## القرارات الهندسية عند غموض النص الأصلي

النص وصف المنطق بشكل مفاهيمي وليس كخوارزمية دقيقة 100%. القرارات التالية اتُخذت
بأفضل تفسير ممكن مع توثيقها بوضوح في الكود (`config.py` وتعليقات كل ملف) حتى يسهل
تعديلها لاحقًا:

- **"Hard Gates" مقابل "Momentum Confirmation"**: النص يقول صراحة "RSI/EMA9-21 ليست
  trigger، بل quality confirmation" — لذلك جعلتها **تسجيل فقط (scoring)** بشكل
  افتراضي، وليست بوابة إلزامية. يوجد Flag في `config.py`
  (`REQUIRE_MOMENTUM_CONFIRMATION_HARD`) لتفعيلها كبوابة إن أردت.
- **"Minor Swing High" للـDisplacement**: فسّرتها كأعلى قمة محلية ضمن نافذة قصيرة
  (12 شمعة) مباشرة قبل شمعة الـsweep، لأن النص يتحدث عن هيكل صغير محلي وليس قمة
  بنيوية بعيدة.
- **معادلة الـShock الأولى** ("abs(return 1H) > 2.5 × ATR-normalized return")
  فُسّرت كـ: العائد الحالي > 2.5 × (ATR14/Close) — أي أن الحركة أكبر من 2.5 "ATR
  نموذجي" بالقيمة النسبية.
- **Market Breadth** لا تملك وزنًا منفصلًا في جدول التسجيل الأصلي (الجدول فيه 8
  مكونات فقط)، فتم دمجها مع "Market Regime" (20 نقطة) كمكوّن مركّب واحد.
- **BE Mode (نقل SL لنقطة التعادل)**: النص يطرح 3 خيارات للمقارنة بالـbacktest
  (Immediate / After structure confirmation / None) دون ترجيح أحدها. تم تنفيذ
  "Immediate عند TP1" فقط كخيار افتراضي بسيط وقابل للتوسعة لاحقًا في
  `Config.BREAKEVEN_MODE`.

## التشغيل

```bash
pip install -r requirements.txt

# 1) تحقق أولًا أن خط الأنابيب يعمل دون أخطاء على بيانات صناعية (لا يتصل بالإنترنت):
python3 test_pipeline.py

# 2) انسخ .env.example إلى .env واملأ التوكن/الشات آي دي الخاصين ببوت Telegram
cp .env.example .env

# 3) شغّل البوت الحي
python3 main.py
```

## ملاحظات تشغيلية

- البوت **لا ينفّذ صفقات فعلية** — فقط يرسل إشارات إلى Telegram. تنفيذ الصفقات
  آليًا (عبر Binance API) قرار منفصل يتطلب إدارة مخاطر إضافية (position sizing،
  إلغاء الأوامر عند الإلغاء/الانتهاء، إلخ) لم يُطلب هنا.
- `PLANNED_TRADE_USDT` في `.env` يُستخدم لتقدير Execution Impact (تأثير حجم
  صفقتك على السعر) — اضبطه على حجم صفقتك الفعلي المعتاد.
- كل القيم الرقمية للاستراتيجية قابلة للتعديل من `config.py` وحده، دون الحاجة
  لمس أي منطق آخر.
- `state_store.py` يحفظ الحالة في ملف JSON محلي (`bot_state.json` افتراضيًا)
  حتى يستمر تتبع الـpending setups بعد إعادة تشغيل البوت.
