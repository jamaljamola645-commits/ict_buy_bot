"""
test_pipeline.py
=================
اختبار تكاملي (integration test) يبني بيانات OHLCV صناعية مُهندَسة عمدًا
لتحقيق تسلسل: Swing Low -> Sweep -> Displacement -> Fresh FVG -> Retracement
-> Confirmation -> Signal، للتأكد أن خط الأنابيب الكامل يعمل دون استثناءات (errors).

لا يتصل هذا الاختبار بالإنترنت / Binance إطلاقًا -- بيانات صناعية بالكامل.
"""

import numpy as np
import pandas as pd

from config import Config
from indicators import ema, rsi, atr
from market_regime import compute_btc_regime
from market_breadth import compute_market_breadth
from asset_quality import check_asset_quality
from htf_bias import check_htf_bias
from signal_engine import scan_symbol_for_new_setup, build_signal
from entry_engine import create_pending_setup, evaluate_pending_setup
from state_store import StateStore


def make_trending_ohlcv(n, start_price=1000.0, drift=0.03, vol=3.0, seed=7):
    rng = np.random.default_rng(seed)
    steps = rng.normal(drift, vol, n)
    close = start_price + np.cumsum(steps)
    open_ = close - rng.normal(0, vol * 0.3, n)
    high = np.maximum(open_, close) + np.abs(rng.normal(0, vol * 0.4, n))
    low = np.minimum(open_, close) - np.abs(rng.normal(0, vol * 0.4, n))
    volume = np.abs(rng.normal(500, 80, n))
    idx = pd.date_range("2026-01-01", periods=n, freq="15min")
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
        index=idx,
    )


def append_rows(df, rows):
    new_idx = pd.date_range(df.index[-1] + pd.Timedelta("15min"), periods=len(rows), freq="15min")
    new_df = pd.DataFrame(rows, index=new_idx)
    return pd.concat([df, new_df])


def build_engineered_15m_df():
    df = make_trending_ohlcv(2200, start_price=1000.0, drift=0.03, vol=3.0, seed=7)

    # نقيس ATR الحالي لنبني الشموع التالية بنسب دقيقة منه
    atr_now = float(atr(df, 14).iloc[-1])
    print(f"[setup] measured ATR before tail construction: {atr_now:.4f}")

    last_close = float(df["close"].iloc[-1])

    # --- شموع سياق قبل الـswing low (نضمن عددًا كافيًا لتغطية نافذة minor_swing_high بالكامل) ---
    ctx = [
        {"open": last_close, "high": last_close + 2, "low": last_close - 1, "close": last_close + 1, "volume": 400},
        {"open": last_close + 1, "high": last_close + 2.5, "low": last_close, "close": last_close + 1.5, "volume": 400},
        {"open": last_close + 1.5, "high": last_close + 3, "low": last_close + 0.5, "close": last_close + 2, "volume": 400},
        {"open": last_close + 2, "high": last_close + 3.5, "low": last_close + 1, "close": last_close + 2.5, "volume": 400},
        {"open": last_close + 2.5, "high": last_close + 4, "low": last_close + 1.5, "close": last_close + 3, "volume": 400},
        {"open": last_close + 3, "high": last_close + 4.5, "low": last_close + 2, "close": last_close + 3.5, "volume": 400},
    ]
    df = append_rows(df, ctx)

    base = float(df["close"].iloc[-1])

    # --- بناء الـSwing Low المؤكد (نافذة 5 شموع: left=2, right=2) ---
    swing = [
        {"open": base, "high": base + 1.0, "low": base - 2.0, "close": base - 0.5, "volume": 400},
        {"open": base - 0.5, "high": base + 0.5, "low": base - 4.0, "close": base - 3.0, "volume": 400},
        {"open": base - 3.0, "high": base - 2.0, "low": base - 9.0, "close": base - 8.0, "volume": 400},  # <- Swing Low هنا
        {"open": base - 8.0, "high": base - 6.0, "low": base - 8.5, "close": base - 7.0, "volume": 400},
        {"open": base - 7.0, "high": base - 5.0, "low": base - 7.5, "close": base - 6.0, "volume": 400},
    ]
    df = append_rows(df, swing)
    swing_low_price = base - 9.0

    # --- شمعة الـSweep: تكسر السوينغ لو ثم تغلق فوقه ---
    sweep_penetration = 0.4 * atr_now  # ضمن [0.10, 1.0] ATR
    sweep_low = swing_low_price - sweep_penetration
    sweep_close = swing_low_price + 1.5
    sweep_row = [{
        "open": base - 6.0, "high": base - 4.5, "low": sweep_low, "close": sweep_close, "volume": 900,
    }]
    df = append_rows(df, sweep_row)

    # --- شمعة الـDisplacement مباشرة بعد الـSweep: جسم كبير >= 0.6 ATR ويكسر minor_swing_high ---
    # نقيس minor_swing_high فعليًا من نفس النافذة التي سيستخدمها الكود (آخر MINOR_SWING_LOOKBACK شمعة)
    # لنضمن أن شمعة الـdisplacement تكسرها بهامش أمان مهما كانت القيم الدقيقة.
    minor_high_measured = float(df["high"].iloc[-Config.MINOR_SWING_LOOKBACK:].max())
    disp_open = sweep_close
    disp_close = max(disp_open + 1.2 * atr_now, minor_high_measured + 0.3 * atr_now)
    disp_row = [{
        "open": disp_open, "high": disp_close + 1.0, "low": disp_open - 0.5, "close": disp_close, "volume": 1500,
    }]
    df = append_rows(df, disp_row)

    print(f"[setup] minor_swing_high measured = {minor_high_measured:.2f}, displacement close = {disp_close:.2f}")

    # --- شمعة تشكيل الـFVG (candle3): low أعلى من high شمعة الـsweep (candle1) ---
    sweep_high = float(df["high"].iloc[-2])  # high شمعة الـsweep = candle1 لهذه الفجوة
    fvg_gap = 0.3 * atr_now
    c3_low = sweep_high + fvg_gap
    c3_row = [{
        "open": disp_close, "high": disp_close + 2.0, "low": c3_low, "close": disp_close + 1.0, "volume": 700,
    }]
    df = append_rows(df, c3_row)

    fvg_low = sweep_high
    fvg_high = c3_low
    entry_price = fvg_low + 0.5 * (fvg_high - fvg_low)
    print(f"[setup] FVG = [{fvg_low:.2f}, {fvg_high:.2f}], entry(50%) = {entry_price:.2f}")

    # --- شمعتان انتظار (لا تلمسان الدخول بعد) ---
    wait_rows = [
        {"open": disp_close + 1.0, "high": disp_close + 3.0, "low": disp_close, "close": disp_close + 1.5, "volume": 600},
        {"open": disp_close + 1.5, "high": disp_close + 2.5, "low": fvg_high + 0.2, "close": fvg_high + 0.5, "volume": 600},
    ]
    df = append_rows(df, wait_rows)

    # --- شمعة الـRetracement: تلمس نسبة 50% من الـFVG دون الإغلاق تحت حافته السفلى ---
    retr_row = [{
        "open": fvg_high + 0.3, "high": fvg_high + 0.5, "low": entry_price - 0.1, "close": fvg_low + (fvg_high - fvg_low) * 0.7, "volume": 950,
    }]
    df = append_rows(df, retr_row)

    return df, {"swing_low": swing_low_price, "sweep_low": sweep_low, "fvg_low": fvg_low,
                "fvg_high": fvg_high, "entry_price": entry_price}


def build_supporting_data(n_4h=260, n_1h=400):
    df_4h = make_trending_ohlcv(n_4h, start_price=1000.0, drift=0.4, vol=6.0, seed=11)
    btc_1h = make_trending_ohlcv(n_1h, start_price=60000.0, drift=8.0, vol=90.0, seed=13)
    return df_4h, btc_1h


def fake_order_book(mid_price):
    bids = [[mid_price - i * 0.05, 50 + i * 2] for i in range(1, 30)]
    asks = [[mid_price + i * 0.05, 50 + i * 2] for i in range(1, 30)]
    return {"bids": bids, "asks": asks}


def main():
    print("=" * 70)
    print("STEP 1: بناء بيانات 15M مُهندسة (sweep -> displacement -> FVG -> retracement)")
    df_15m, marks = build_engineered_15m_df()
    print(f"عدد الشموع الكلي: {len(df_15m)}")

    print("\nSTEP 2: بيانات داعمة (4H HTF + BTC 1H)")
    df_4h, btc_1h = build_supporting_data()

    print("\nSTEP 3: فحص Market Regime (BTC)")
    regime = compute_btc_regime(btc_1h, breadth_pct=60.0, prior_breadth_pct=62.0)
    print(regime)
    assert regime["trend_ok"] is True, "توقعنا اتجاه BTC صاعد في البيانات الصناعية"
    assert regime["shock"] is False, "لا يجب أن تُصنَّف بيانات صاعدة هادئة كصدمة"

    print("\nSTEP 4: فحص Market Breadth")
    universe_4h = {"TEST/USDT": df_4h, "OTHER1/USDT": df_4h, "OTHER2/USDT": df_4h}
    breadth = compute_market_breadth(universe_4h)
    print(breadth)

    print("\nSTEP 5: فحص HTF Bias (4H)")
    htf = check_htf_bias(df_4h)
    print(htf)

    print("\nSTEP 6: فحص جودة الأصل (Order Book وهمي)")
    mid_price = float(df_15m["close"].iloc[-1])
    ob = fake_order_book(mid_price)
    daily_vol_hist = pd.Series(np.random.default_rng(3).uniform(8_000_000, 20_000_000, 30))
    aq = check_asset_quality("TEST/USDT", quote_volume_24h=15_000_000, order_book=ob,
                              daily_quote_volume_history=daily_vol_hist, listing_age_days=400)
    print(aq)

    print("\nSTEP 7: مسح خط الأنابيب (Sweep -> Displacement -> Fresh FVG)")
    detection = scan_symbol_for_new_setup(df_15m)
    assert detection is not None, "فشل اكتشاف الـsetup المُهندَس -- تحقق من بناء البيانات"
    print("sweep:", detection["sweep"])
    print("displacement:", detection["displacement"])
    print("fvg:", detection["fvg"])

    print("\nSTEP 8: إنشاء Pending Setup ثم تقييمه عبر الشموع (retracement/expiry/invalidation)")
    setup = create_pending_setup("TEST/USDT", detection["sweep"], detection["fvg"], detection["atr_val"], now_ts=0.0)
    print("pending setup:", setup)

    rsi14 = rsi(df_15m["close"], 14)
    ema9 = ema(df_15m["close"], 9)
    ema21 = ema(df_15m["close"], 21)

    result = evaluate_pending_setup(setup, df_15m, rsi14, ema9, ema21)
    print("evaluate_pending_setup ->", result)
    assert result["action"] == "TRIGGER", f"توقعنا TRIGGER عند لمس نسبة الدخول، حصلنا: {result}"

    print("\nSTEP 9: بناء الإشارة النهائية (SL/TP/Net RR/EV/Score)")
    signal = build_signal(
        symbol="TEST/USDT",
        entry=setup.entry_price,
        sl=setup.sl,
        atr_val=detection["atr_val"],
        df_4h_htf=df_4h,
        regime=regime,
        breadth=breadth,
        htf_bias=htf,
        asset_quality=aq,
        rvol_val=1.8,
        sweep=detection["sweep"],
        displacement=detection["displacement"],
        fvg=detection["fvg"],
        confirmation=result["confirmation"],
    )
    print(signal)

    print("\nSTEP 10: اختبار State Store (حفظ/قراءة/حذف)")
    store = StateStore(path="/tmp/ict_bot_test_state.json")
    store.add_pending_setup(setup)
    reloaded = StateStore(path="/tmp/ict_bot_test_state.json")
    fetched = reloaded.get_pending_setup("TEST/USDT")
    assert fetched is not None and fetched.symbol == "TEST/USDT"
    reloaded.mark_signal_sent("TEST/USDT", cooldown_minutes=60)
    assert reloaded.is_in_cooldown("TEST/USDT") is True
    reloaded.remove_pending_setup("TEST/USDT")
    assert reloaded.get_pending_setup("TEST/USDT") is None
    print("State store: OK")

    print("\n" + "=" * 70)
    if signal["rejected"]:
        print(f"النتيجة: تم رفض الإشارة بسبب: {signal.get('reason')} (هذا وارد حسب البيانات العشوائية للـHTF/TP2)")
        print("لكن المهم: خط الأنابيب بالكامل عمل دون أي استثناء (Exception) من أوله لآخره.")
    else:
        print(f"النتيجة: تم توليد إشارة شراء فعلية — Score={signal['score']} ({signal['rating']}), Net RR={signal['net_rr']:.2f}")
    print("=" * 70)
    print("\n✅ PIPELINE TEST PASSED — لا أخطاء (no exceptions) عبر كامل السلسلة.")


if __name__ == "__main__":
    main()
