"""Local tests: manual NayaPay/Easypaisa checkout + payment-mail match.
No real money, no real email (senders disabled), isolated temp DB.
Run: python3 tests-payment-mail.py
"""
import os, sys, tempfile
from datetime import datetime, timezone
from email.utils import format_datetime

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
      o["status"] == "pending" and o["payment_method"] == "nayapay"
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
# Ye test order pending na rakho, warna naye rule mein ye bhi same-amount
# candidate ban kar aage ke clear-match tests ko ambiguous kar dega.
c = bot.db()
c.execute("UPDATE orders SET status='rejected' WHERE code=?", (out.get("order_code"),))
c.commit(); c.close()

# Payment match: auth required
s, out = bot.handle_payment_mail_match({"amount": amt1, "tid": "T1", "method": "nayapay"}, {})
check("match no secret 401", s == 401)

# Ambiguous: dusra pending order same amount banao
s, out2 = bot.handle_web_checkout(
    {"product_id": pid, "contact": "buyer2@example.com",
     "payment_method": "nayapay", "success_base": "https://pheonixshop.store"}, H)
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
    {"amount": amt1, "tid": "TID-OK-1", "method": "nayapay",
     "sender_name": "Buyer", "sender_number": "+923001234567"}, H)
check("clear match delivered", s == 200 and out.get("matched") and out.get("delivered")
      and out.get("order_code") == code1, f"{s} {out}")
c = bot.db()
o = c.execute("SELECT status, proof FROM orders WHERE code=?", (code1,)).fetchone()
c.close()
check("matched order paid status", o["status"] == "zurva_processing" and "TID-OK-1" in (o["proof"] or ""))

# Duplicate TID dobara use nahi
s, out = bot.handle_payment_mail_match(
    {"amount": amt1, "tid": "TID-OK-1", "method": "nayapay"}, H)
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

# ---------- 30s watcher parser + process (sample mails, asal nahi) ----------
def _raw_mail(frm, subj, body, mid):
    return (f"From: {frm}\r\nSubject: {subj}\r\nMessage-ID: <{mid}>\r\n"
            f"Date: {format_datetime(datetime.now(timezone.utc))}\r\n"
            f"Content-Type: text/plain; charset=utf-8\r\n\r\n{body}").encode()

p = bot.parse_payment_mail(
    "NayaPay <service@nayapay.com>", "Money received",
    "You have received PKR 366 from: Ahmed Khan 03001234567. "
    "Transaction ID: NP123456789", "Wed, 23 Dec 2026 14:30:00 +0500")
check("parser nayapay received", p["kind"] == "payment" and p["method"] == "nayapay"
      and p["amount"] == 366 and p["tid"] == "NP123456789"
      and "Ahmed" in p["sender_name"], str(p))

p = bot.parse_payment_mail(
    "Easypaisa <alerts@easypaisa.com.pk>", "Amount credited",
    "Rs. 500 has been credited to your Easypaisa account. "
    "Sender: Ali Raza 03451234567. TID: EP987654321", "")
check("parser easypaisa received", p["kind"] == "payment" and p["method"] == "easypaisa"
      and p["amount"] == 500 and p["tid"] == "EP987654321", str(p))

p = bot.parse_payment_mail(
    "NayaPay <service@nayapay.com>", "Your OTP for email verification",
    "Your One Time PIN is 123456. You received this request.", "")
check("parser otp ignore", p["kind"] == "ignore", str(p))

p = bot.parse_payment_mail(
    "NayaPay <service@nayapay.com>", "Money received",
    "You have received money in your wallet.", "")
check("parser unparseable no amount/tid", p["kind"] == "unparseable", str(p))

# Ambiguous watcher mail: 2 pending same amount -> delivery nahi
def _manual_order(contact):
    _s, _o = bot.handle_web_checkout(
        {"product_id": pid, "contact": contact,
         "payment_method": "manual_nayapay_easypaisa",
         "success_base": "https://pheonixshop.store"}, H)
    return _o["order_code"], _o["amount_pkr"]

wcode1, wamt = _manual_order("watch1@example.com")
wcode2, _ = _manual_order("watch2@example.com")
before = len(delivered)
amb_raw = _raw_mail("NayaPay <service@nayapay.com>", "Money received",
    f"You have received PKR {wamt} from: Buyer One 03009998887. "
    "Transaction ID: NP-AMB-77", "amb1@test")
res = bot.process_payment_mail(amb_raw)
check("watcher ambiguous no deliver", res == "ambiguous" and len(delivered) == before, res)
res = bot.process_payment_mail(amb_raw)
check("watcher duplicate message skip", res == "duplicate" and len(delivered) == before, res)

# OTP mail process ignore, delivery nahi
res = bot.process_payment_mail(_raw_mail(
    "NayaPay <service@nayapay.com>", "Your OTP",
    "Your One Time PIN is 654321", "otp1@test"))
check("watcher otp ignore", res == "ignore" and len(delivered) == before, res)

# Ek reject karke clear watcher match -> auto deliver
c = bot.db()
c.execute("UPDATE orders SET status='rejected' WHERE code=?", (wcode2,))
c.commit(); c.close()
res = bot.process_payment_mail(_raw_mail(
    "NayaPay <service@nayapay.com>", "Money received",
    f"You have received PKR {wamt} from: Buyer One 03009998887. "
    "Transaction ID: NP-OK-77", "ok1@test"))
check("watcher clear match delivered", res == f"matched:{wcode1}"
      and len(delivered) == before + 1, res)

# Watcher env default 30s, off jab user/pass na hon
check("watcher poll default 30", bot._payment_mail_env()["poll"] == 30)


# Admin product edit + order delete
c = bot.db()
cur = c.execute("INSERT INTO web_users(email,name,password_hash,created_at,phone,is_admin) VALUES(?,?,?,?,?,1)",
                ("admin@test.local","Admin","x",bot._now_str(),"+920000000000"))
admin_uid = cur.lastrowid; c.commit(); c.close()
admin_tok = bot._create_web_session(admin_uid, is_admin=1)
AH = {"Authorization": "Bearer " + admin_tok}
s, out = bot.handle_admin_product_create({"name":"Test Edit Product","price_pkr":100,"category":"Test","kind":"account"}, AH)
check("admin product create", s == 201, f"{s} {out}")
epid = out.get("id")
s, out = bot.handle_admin_product_edit({"name":"Test Edited","price_pkr":150,"category":"NewCat","kind":"mail"}, AH, epid)
check("admin product edit", s == 200 and out.get("name")=="Test Edited" and out.get("price_pkr")==150, f"{s} {out}")
s, out = bot.handle_admin_product_edit({"name":"X"}, {}, epid)
check("admin product edit no auth", s in (401,403), f"{s}")
s, out = bot.handle_admin_stock_add({"lines":["login1|pass1","login2|pass2"]}, AH, epid)
check("admin stock add", s == 200 and out.get("added")==2, f"{s} {out}")
s, out = bot.handle_admin_stock_remove({"count":2}, AH, epid)
check("admin stock clear", s == 200 and out.get("removed")==2, f"{s} {out}")
s, out = bot.handle_admin_product_delete(AH, epid)
check("admin product delete", s == 200, f"{s} {out}")
# Order delete: pending delete, delivered block
dcode, _damt = _manual_order("del@example.com")
s, out = bot.handle_admin_order_action(AH, dcode, "delete")
check("admin order delete pending", s == 200 and out.get("status")=="deleted", f"{s} {out}")
c = bot.db(); c.execute("UPDATE orders SET status='delivered' WHERE code=?", (wcode1,)); c.commit(); c.close()
s, out = bot.handle_admin_order_action(AH, wcode1, "delete")
check("admin order delete delivered blocked", s == 400, f"{s} {out}")


# Separate methods checkout par alag save hotay hain
s, eo = bot.handle_web_checkout({"product_id": pid, "contact": "easyonly@example.com",
    "payment_method": "easypaisa", "success_base": "https://pheonixshop.store"}, H)
check("easypaisa stored separate", eo.get("payment_method") == "easypaisa", str(eo))
# Duplicate pending same buyer/items/method -> existing, naya order nahi
s, eo2 = bot.handle_web_checkout({"product_id": pid, "contact": "easyonly@example.com",
    "payment_method": "easypaisa", "success_base": "https://pheonixshop.store"}, H)
check("duplicate pending existing order", eo2.get("existing") and eo2.get("order_code") == eo.get("order_code"), str(eo2))
# Zurva duplicate -> same order, fresh link
bot.zurvapay_initiate = lambda *a, **k: ("https://pay.example/fresh", None)
s, zo1 = bot.handle_web_checkout({"product_id": pid, "contact": "zurva@example.com",
    "payment_method": "zurvapay", "success_base": "https://pheonixshop.store"}, H)
s, zo2 = bot.handle_web_checkout({"product_id": pid, "contact": "zurva@example.com",
    "payment_method": "zurvapay", "success_base": "https://pheonixshop.store"}, H)
check("zurva duplicate same order fresh link", zo2.get("existing") and zo2.get("order_code") == zo1.get("order_code")
      and zo2.get("checkout_url") == "https://pay.example/fresh", str(zo2))
bot.zurvapay_initiate = _orig_init
# Zurva success redirect pheonixshop order page (root-cause regression)
tgt = bot.zurvapay_redirect_target("success", zo1.get("order_code"))
check("zurva redirect pheonix order page", tgt.startswith("https://pheonixshop.store/order.html?code="), tgt)

# Junaid rule: payment jis bhi account mein confirm ho, method farq par
# delivery nahi rukegi. Unique amounts taake purane pending orders asar na karein.
def _mk_order(code, method, amount):
    c = bot.db()
    cur = c.execute(
        "INSERT INTO orders(user_id,username,product_id,payment_method,amount_text,"
        "status,created_at,code,amount_pkr,channel,web_contact) "
        "VALUES(0,?,?,?,?,'pending',?,?,?,'web',?)",
        (code + "@example.com", pid, method, f"Rs {amount}",
         datetime.now().strftime("%Y-%m-%d %H:%M"), code, amount,
         code + "@example.com"))
    c.commit(); oid = cur.lastrowid; c.close()
    return oid

# ZurvaPay order + NayaPay payment confirm -> deliver (RS-297365 case)
zoid = _mk_order("RS-XMETHOD1", "zurvapay", 777001)
delivered.clear()
s, out = bot.handle_payment_mail_match(
    {"amount": 777001, "tid": "NP-XMETHOD-1", "method": "nayapay",
     "sender_name": "Junaid Nazeer"}, H)
check("zurvapay order nayapay payment delivered",
      s == 200 and out.get("matched") and out.get("delivered")
      and out.get("order_code") == "RS-XMETHOD1" and delivered == [zoid],
      f"{s} {out} delivered={delivered}")
# Duplicate TID dobara delivery nahi
s, out = bot.handle_payment_mail_match(
    {"amount": 777001, "tid": "NP-XMETHOD-1", "method": "nayapay"}, H)
check("cross-method duplicate tid blocked", s == 409 and delivered == [zoid],
      f"{s} {out}")
# Easypaisa order + ZurvaPay confirmation -> deliver
eoid = _mk_order("RS-XMETHOD2", "easypaisa", 777003)
delivered.clear()
s, out = bot.handle_payment_mail_match(
    {"amount": 777003, "tid": "ZV-XMETHOD-1", "method": "zurvapay"}, H)
check("easypaisa order zurvapay payment delivered",
      s == 200 and out.get("matched") and delivered == [eoid], f"{s} {out}")
# Ambiguous: do pending same amount, mukhtalif methods -> delivery nahi, flag
_mk_order("RS-XAMB1", "nayapay", 777002)
_mk_order("RS-XAMB2", "zurvapay", 777002)
delivered.clear()
s, out = bot.handle_payment_mail_match(
    {"amount": 777002, "tid": "EP-XAMB-1", "method": "easypaisa"}, H)
check("cross-method ambiguous no delivery",
      s == 200 and out.get("reason") == "ambiguous" and not delivered,
      f"{s} {out} delivered={delivered}")

bot.fulfill_web_order = _orig_fulfill
print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)