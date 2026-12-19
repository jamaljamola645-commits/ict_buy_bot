import os, time, hmac, hashlib, urllib.parse, requests
from decimal import Decimal, ROUND_DOWN

ENV = os.getenv("BINANCE_ENV", "testnet")            # testnet | live
BASE = {"testnet": "https://testnet.binance.vision",
        "live": "https://api.binance.com"}[ENV]
KEY = os.environ["BINANCE_API_KEY"]
SECRET = os.environ["BINANCE_API_SECRET"]

def _call(method, path, params=None, signed=True):
    params = dict(params or {})
    headers = {"X-MBX-APIKEY": KEY}
    if signed:
        params["timestamp"] = int(time.time() * 1000)
        params["recvWindow"] = 5000
        qs = urllib.parse.urlencode(params)
        sig = hmac.new(SECRET.encode(), qs.encode(), hashlib.sha256).hexdigest()
        url = f"{BASE}{path}?{qs}&signature={sig}"
    else:
        url = f"{BASE}{path}?{urllib.parse.urlencode(params)}"
    r = requests.request(method, url, headers=headers, timeout=10)
    if r.status_code >= 500:   # الحالة غير معروفة وقد يكون الأمر نُفّذ
        raise RuntimeError(f"UNKNOWN status {r.status_code}: تحقق من الأوامر المفتوحة قبل إعادة المحاولة")
    data = r.json()
    if r.status_code != 200:
        raise RuntimeError(data)
    return data

def _floor(value, step):
    step = Decimal(str(step)); v = Decimal(str(value))
    return (v / step).to_integral_value(rounding=ROUND_DOWN) * step

def _filters(symbol):
    info = _call("GET", "/api/v3/exchangeInfo", {"symbol": symbol}, signed=False)
    f = {x["filterType"]: x for x in info["symbols"][0]["filters"]}
    return (f["PRICE_FILTER"]["tickSize"], f["LOT_SIZE"]["stepSize"],
            Decimal((f.get("NOTIONAL") or f.get("MIN_NOTIONAL"))["minNotional"]))

def place_signal_trade(symbol, entry, stop, tp1, tp2, usdt_size, expiry_min=30):
    tick, step, min_notional = _filters(symbol)
    qty_total = _floor(Decimal(str(usdt_size)) / Decimal(str(entry)), step)
    q1 = _floor(qty_total / 2, step); q2 = qty_total - q1
    if q1 * Decimal(str(entry)) < min_notional or q2 * Decimal(str(entry)) < min_notional:
        raise ValueError("الحجم أقل من الحد الأدنى للصفقة، زد usdt_size")

    p = lambda x: format(_floor(x, tick), "f")
    q = lambda x: format(x, "f")
    stop_limit = p(Decimal(str(stop)) * Decimal("0.998"))   # سعر التنفيذ أسفل سعر التفعيل قليلاً

    lists = []
    for qty, tp in ((q1, tp1), (q2, tp2)):
        res = _call("POST", "/api/v3/orderList/otoco", {
            "symbol": symbol,
            "workingType": "LIMIT", "workingSide": "BUY",
            "workingPrice": p(entry), "workingQuantity": q(qty),
            "workingTimeInForce": "GTC",
            "pendingSide": "SELL", "pendingQuantity": q(qty),
            "pendingAboveType": "LIMIT_MAKER", "pendingAbovePrice": p(tp),
            "pendingBelowType": "STOP_LOSS_LIMIT",
            "pendingBelowPrice": stop_limit,
            "pendingBelowStopPrice": p(stop),
            "pendingBelowTimeInForce": "GTC",
        })
        lists.append(res["orderListId"])
    return {"orderListIds": lists, "expires_at": time.time() + expiry_min * 60}

def cancel_list(symbol, order_list_id):
    return _call("DELETE", "/api/v3/orderList",
                 {"symbol": symbol, "orderListId": order_list_id})
