"""Local tests: manual NayaPay/Easypaisa checkout + payment-mail match.
No real money, no real email (senders disabled), isolated temp DB.
Run: python3 tests-payment-mail.py
"""
import os, sys, tempfile

_tmp = tempfile.mkdtemp(prefix="shop-test-")
os.environ["DB_PATH"] = os.path.join(_tmp, "test-shop.db")
os.environ["WEB_API_SECRET"] = "test-secret-123"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bot

# Kabhi asal email na jaye.
bot.RESEND_API_KEY = ""
bot.SMTP_USER = ""
bot.SMTP_PASS = ""
bot.WEB_API_SECRET = "test-secret-123"
H = {"X-Web-Secret": "test-secret-123"}

PASS, FAIL = [], []
def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (f" — {extra}" if extra and not cond else ""))

bot.init_db()

# Email from defaults (domain mail)
check("email from orders", "orders@pheonixshop.store" in bot._email_from_for("orders"))
check("email from otp", "otp@pheonixshop.store" in bot._email_from_for("otp"))
check("email reply-to support", bot.EMAIL_REPLY_TO == "support@pheonixshop.store")

# Manual checkout: pending order, exact amount, code + number
c = bot.db()
prod = c.execute("SELECT id FROM products ORDER BY id LIMIT 1").fetchone()
c.close()
pid = prod["id"]
s, out = bot.handle_web_checkout(
    {"product_id": pid, "contact": "buyer@example.com",
     "payment_method": "manual_nayapay_easypaisa",
     "success_base": "https://pheonixshop.store"}, H)
check("manual checkout 200", s == 200 and out.get("manual"), f"{s} {out}")
check("manual checkout number", out.get("pay_number") == "+92 371 6248783")
check("manual checkout name", out.get("pay_name") == "Junaid Nazeer")
code1, tok1, amt1 = out.get("order_code"), out.get("delivery_token"), out.get("amount_pkr")
check("manual checkout code+amount", bool(code1) and amt1 > 0)
c = bot.db()
o = c.execute("SELECT * FROM orders WHERE code=?", (code1,)).fetchone()
c.close()
check("manual order pending+method",
      o["status"] == "pending" and o["payment_method"] == "manual_nayapay_easypaisa"
      and o["amount_pkr"] == amt1)

# Order status shows auto-delivery message, no checkout_url
s, out = bot.handle_order_status(code1, tok1, H, "1.2.3.4")
check("order status manual_pending", s == 200 and out.get("status") == "manual_pending", f"{s} {out}")
check("order status pay number", out.get("pay_number") == "+92 371 6248783")

# Bad method rejected, zurva default untouched shape (mock initiate)
s, out = bot.handle_web_checkout({"product_id": pid, "payment_method": "bitcoin"}, H)
check("bad payment_method 400", s == 400)
_orig_init = bot.zurvapay_initiate
bot.zurvapay_initiate = lambda *a, **k: ("https://pay.example/x", None)
s, out = bot.handle_web_checkout({"product_id": pid, "contact": "z@example.com"}, H)
check("zurva checkout still works", s == 200 and out.get("checkout_url"), f"{s} {out}")
bot.zurvapay_initiate = _orig_init

# Payment match: auth required
s, out = bot.handle_payment_mail_match({"amount": amt1, "tid": "T1", "method": "nayapay"}, {})
check("match no secret 401", s == 401)

# Ambiguous: dusra pending order same amount banao
s, out2 = bot.handle_web_checkout(
    {"product_id": pid, "contact": "buyer2@example.com",
     "payment_method": "easypaisa", "success_base": "https://pheonixshop.store"}, H)
code2 = out2.get("order_code")
delivered = []
_orig_fulfill = bot.fulfill_web_order
bot.fulfill_web_order = lambda oid: (delivered.append(oid), (True, "delivered (test)"))[1]
s, out = bot.handle_payment_mail_match(
    {"amount": amt1, "tid": "TID-AMB-1", "method": "nayapay",
     "sender_name": "Buyer", "sender_number": "+923001234567"}, H)
check("ambiguous no delivery", s == 200 and out.get("reason") == "ambiguous" and not delivered,
      f"{s} {out}")
c = bot.db()
n = c.execute("SELECT COUNT(*) n FROM issues WHERE kind='payment_ambiguous'").fetchone()["n"]
c.close()
check("ambiguous flagged in issues", n >= 1)

# Ek order reject karke clear match banao (admin action bina session fail)
s, out = bot.handle_admin_order_action({}, code2, "reject")
check("admin reject no session 401/403", s in (401, 403))
c = bot.db()
c.execute("UPDATE orders SET status='rejected' WHERE code=?", (code2,))
c.commit(); c.close()

# Clear match -> approve + deliver (fulfill stub), TID record
s, out = bot.handle_payment_mail_match(
    {"amount": amt1, "tid": "TID-OK-1", "method": "easypaisa",
     "sender_name": "Buyer", "sender_number": "+923001234567"}, H)
check("clear match delivered", s == 200 and out.get("matched") and out.get("delivered")
      and out.get("order_code") == code1, f"{s} {out}")
c = bot.db()
o = c.execute("SELECT status, proof FROM orders WHERE code=?", (code1,)).fetchone()
c.close()
check("matched order paid status", o["status"] == "zurva_processing" and "TID-OK-1" in (o["proof"] or ""))

# Duplicate TID dobara use nahi
s, out = bot.handle_payment_mail_match(
    {"amount": amt1, "tid": "TID-OK-1", "method": "easypaisa"}, H)
check("duplicate TID 409", s == 409 and out.get("error") == "duplicate_tid", f"{s} {out}")

# No match (ghalat amount) flag, delivery nahi
before = len(delivered)
s, out = bot.handle_payment_mail_match(
    {"amount": amt1 + 7, "tid": "TID-NONE-1", "method": "nayapay"}, H)
check("no match flagged no delivery",
      s == 200 and out.get("reason") == "no_match" and len(delivered) == before)

# Purana order window se bahar: created_at 10 din pehle
s, out3 = bot.handle_web_checkout(
    {"product_id": pid, "contact": "old@example.com",
     "payment_method": "manual", "success_base": "https://pheonixshop.store"}, H)
c = bot.db()
c.execute("UPDATE orders SET created_at='2020-01-01 10:00' WHERE code=?", (out3["order_code"],))
c.commit(); c.close()
s, out = bot.handle_payment_mail_match(
    {"amount": amt1, "tid": "TID-OLD-1", "method": "nayapay"}, H)
check("old order outside window no match", out.get("reason") == "no_match", f"{s} {out}")

bot.fulfill_web_order = _orig_fulfill
print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
