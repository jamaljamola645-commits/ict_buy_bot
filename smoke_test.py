"""اختبار الاتصال والمفتاح (للقراءة فقط، لا يضع أي أمر).
Linux/Mac:  BINANCE_ENV=demo BINANCE_API_KEY=... BINANCE_API_SECRET=... python smoke_test.py"""
import binance_exec as bx

print("البيئة:", bx.ENV, "|", bx.BASE)
print("الوقت:", bx._call("GET", "/api/v3/time", signed=False))
acc = bx._call("GET", "/api/v3/account")
print("canTrade:", acc.get("canTrade"))
print("الأرصدة:", {b["asset"]: b["free"] for b in acc["balances"] if float(b["free"]) > 0})
print("أوامر مفتوحة:", len(bx.open_orders()))
