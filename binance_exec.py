"""تنفيذ الإشارات على Binanc e Spot (Testnet افتراضياً) عبر OTOCO:
أمر شراء LIMIT، وعند تنفيذه تُفعَّل تلقائياً أوامر الهدف (LIMIT_MAKER) ووقف الخسارة (STOP_LOSS_LIMIT)."""
import os, time, hmac, hashlib, urllib.parse, logging
from decimal import Decimal, ROUND_DOWN
import requests

log = logging.getLogger("binance_exec")

ENV = os.getenv("BINANCE_ENV", "demo")  # demo | testnet | live
BASE = {"demo": "https://demo-api.binance.com",
        "testnet": "https://testnet.binance.vision",
        "live": "https://api.binance.com"}[ENV]
if ENV == "live" and os.getenv("ALLOW_LIVE") != "1":
    # حماية: لا تنفيذ بأموال حقيقية إلا بتأكيد صريح
    raise RuntimeError("BINANCE_ENV=live يتطلب ALLOW_LIVE=1 صراحةً")
KEY = os.getenv("BINANCE_API_KEY1", "")
SECRET = os.getenv("BINANCE_API_SECRET1", "")
# رسوم الشراء تُخصم من العملة المشتراة، فنُنقص كمية أمر البيع قليلاً
FEE_BUFFER = Decimal(os.getenv("FEE_BUFFER", "0.0015"))


def _call(method, path, params=None, signed=True):
    if signed and not (KEY and SECRET):
        raise RuntimeError("BINANCE_API_KEY1 / BINANCE_API_SECRET1 غير مضبوطة")
    params = dict(params or {})
    if signed:
        params["timestamp"] = int(time.time() * 1000)
        params["recvWindow"] = 5000
    qs = urllib.parse.urlencode(params)
    if signed:
        sig = hmac.new(SECRET.encode(), qs.encode(), hashlib.sha256).hexdigest()
        qs = f"{qs}&signature={sig}"
    r = requests.request(method, f"{BASE}{path}?{qs}",
                         headers={"X-MBX-APIKEY": KEY}, timeout=10)
    if r.status_code >= 500:
        # حالة التنفيذ غير معروفة: قد يكون الأمر نُفّذ فعلاً
        raise RuntimeError(f"UNKNOWN status {r.status_code}: افحص الأوامر المفتوحة قبل إعادة المحاولة")
    data = r.json()
    if r.status_code != 200:
        raise RuntimeError(data)
    return data


def _floor(value, step):
    step = Decimal(str(step))
    return (Decimal(str(value)) / step).to_integral_value(rounding=ROUND_DOWN) * step


def _fmt(x):
    return format(x, "f")


def _symbol_info(symbol):
    info = _call("GET", "/api/v3/exchangeInfo", {"symbol": symbol}, signed=False)
    return info["symbols"][0]


def place_signal_trade(symbol, entry, stop, tp1, tp2, usdt_size):
    """يضع أمر شراء Limit + (هدف ووقف) عبر OTOCO.
    إن وُجد هدفان مختلفان: تُقسم الكمية نصفين (OTOCO لكل نصف، ولكل نصف نفس الستوب)."""
    symbol = symbol.replace("/", "").upper()
    entry, stop = Decimal(str(entry)), Decimal(str(stop))
    targets = sorted({Decimal(str(x)) for x in (tp1, tp2) if x is not None})
    targets = [t for t in targets if t > entry]
    if not targets or not (stop < entry):
        raise ValueError(f"أسعار غير منطقية: stop={stop} entry={entry} targets={targets}")

    sym = _symbol_info(symbol)
    if sym["status"] != "TRADING" or not (sym.get("ocoAllowed") and sym.get("otoAllowed")):
        raise ValueError(f"{symbol} لا يدعم OTOCO أو غير متاح للتداول")

    f = {x["filterType"]: x for x in sym["filters"]}
    tick = f["PRICE_FILTER"]["tickSize"]
    step = f["LOT_SIZE"]["stepSize"]
    min_qty = Decimal(f["LOT_SIZE"]["minQty"])
    nf = f.get("NOTIONAL") or f.get("MIN_NOTIONAL")
    min_notional = Decimal(nf["minNotional"]) if nf else Decimal(0)

    entry_p, stop_p = _floor(entry, tick), _floor(stop, tick)
    stop_limit = _floor(stop_p * Decimal("0.998"), tick)  # سعر التنفيذ أسفل سعر التفعيل قليلاً
    tps = [_floor(t, tick) for t in targets[:2]]

    qty_total = _floor(Decimal(str(usdt_size)) / entry_p, step)

    def ok(q):
        return q >= min_qty and q * entry_p >= min_notional

    if len(tps) == 2:
        q1 = _floor(qty_total / 2, step)
        q2 = qty_total - q1
        legs = [(q1, tps[0]), (q2, tps[1])] if ok(q1) and ok(q2) else None
    else:
        legs = None
    if legs is None:
        if not ok(qty_total):
            raise ValueError("الحجم أقل من الحد الأدنى للصفقة، زد TRADE_USDT")
        legs = [(qty_total, tps[0])]

    ids = []
    try:
        for qty, tp in legs:
            sell_qty = _floor(qty * (1 - FEE_BUFFER), step)
            if sell_qty < min_qty:
                sell_qty = qty
            res = _call("POST", "/api/v3/orderList/otoco", {
                "symbol": symbol,
                "workingType": "LIMIT", "workingSide": "BUY",
                "workingPrice": _fmt(entry_p), "workingQuantity": _fmt(qty),
                "workingTimeInForce": "GTC",
                "pendingSide": "SELL", "pendingQuantity": _fmt(sell_qty),
                "pendingAboveType": "LIMIT_MAKER", "pendingAbovePrice": _fmt(tp),
                "pendingBelowType": "STOP_LOSS_LIMIT",
                "pendingBelowPrice": _fmt(stop_limit),
                "pendingBelowStopPrice": _fmt(stop_p),
                "pendingBelowTimeInForce": "GTC",
            })
            ids.append(res["orderListId"])
    except Exception:
        for oid in ids:  # لا نترك نصف صفقة
            try:
                cancel_list(symbol, oid)
            except Exception as e:
                log.error("فشل إلغاء %s: %s", oid, e)
        raise

    return {"symbol": symbol, "orderListIds": ids, "entry": _fmt(entry_p),
            "stop": _fmt(stop_p), "targets": [_fmt(t) for _, t in legs],
            "qty": _fmt(sum(q for q, _ in legs))}


def open_orders(symbol=None):
    return _call("GET", "/api/v3/openOrders", {"symbol": symbol} if symbol else {})


def cancel_list(symbol, order_list_id):
    return _call("DELETE", "/api/v3/orderList",
                 {"symbol": symbol, "orderListId": order_list_id})
