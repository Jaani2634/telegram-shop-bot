"""xmail feature tests — mock API, isolated temp DB, no real mail.
Run: python tests-xmail.py"""
import asyncio, os, sys, tempfile
_tmp = tempfile.mkdtemp(prefix="xmail-test-")
os.environ["DB_PATH"] = os.path.join(_tmp, "test-shop.db")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bot
bot.RESEND_API_KEY = ""; bot.SMTP_USER = ""; bot.SMTP_PASS = ""

PASS, FAIL = [], []
def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (f" — {extra}" if extra and not cond else ""))

bot.init_db()

# Mock xmail API
def fake_api(path):
    if path.startswith("/random-domains"):
        return {"domains": ["mailflare.pheonixshop.store"]}
    if path.endswith("/?page=1&limit=50"):
        return {"emails": [{"id": "m1", "subject": "Your code 482913"}]}
    if path.endswith("/m1"):
        # Asal detail API fields: sender + html_body (text nahi hota)
        return {"id": "m1", "subject": "Your code", "sender": "a@b.com",
                "date": "23 Dec 2026",
                "html_body": "<p>Your OTP is <b>482913</b></p>"
                             "<p>Confirm: <a href='https://example.com/confirm?x=1'>here</a></p>"}
    raise AssertionError(path)
bot._xmail_api_get = fake_api

# Naya address + DB save
user, domain = bot.xmail_new_address(111)
check("xmail new address", bool(user) and domain == "mailflare.pheonixshop.store")
check("xmail address DB save", bot.xmail_get_address(111) == (user, domain))

# Custom username sanitize
u2, d2 = bot.xmail_new_address(222, custom="Junaid.123@x.com")
check("xmail custom username", u2 == "junaid.123" and bot.xmail_get_address(222) == (u2, d2))

# Inbox + mail + OTP
mails = bot.xmail_fetch_inbox(user, domain)
check("xmail inbox", len(mails) == 1 and mails[0]["id"] == "m1")
m = bot.xmail_fetch_mail(user, domain, "m1")
_parts = bot.xmail_mail_parts({}, m)
check("xmail html_body parse", "482913" in _parts["body"] and "<p>" not in _parts["body"]
      and _parts["sender"] == "a@b.com" and _parts["otp"] == "482913")
check("xmail link extract", _parts["links"] == ["https://example.com/confirm?x=1"])

# Main menu button + xmail keyboard
kb = bot.menu_kb(111).inline_keyboard
flat = [b.callback_data for row in kb for b in row]
check("main menu xmail button", "menu_xmail" in flat)
xflat = [b.callback_data for row in bot.xmail_kb().inline_keyboard for b in row]
check("xmail kb buttons", all(x in xflat for x in ("xm_new", "xm_mine", "xm_inbox", "xm_custom")))

# Callback flow with fake query/context
class FakeQ:
    def __init__(self): self.text = None; self.kb = None
    async def edit_message_text(self, text, parse_mode=None, reply_markup=None):
        self.text = text; self.kb = reply_markup
class Ctx: user_data = {}

async def run_callbacks():
    q, ctx = FakeQ(), Ctx()
    ok = await bot._xmail_callback(q, ctx, 111, "menu_xmail")
    check("callback menu_xmail", ok and "xmail" in q.text)
    ok = await bot._xmail_callback(q, ctx, 111, "xm_mine")
    check("callback xm_mine address", ok and f"{user}@{domain}" in q.text)
    ok = await bot._xmail_callback(q, ctx, 111, "xm_inbox")
    check("callback xm_inbox list", ok and "Inbox" in q.text and ctx.user_data.get("xmail_ids") == ["m1"]
          and any(b.text.startswith("📩 Mail kholo") for row in q.kb.inline_keyboard for b in row))
    ok = await bot._xmail_callback(q, ctx, 111, "xm_mail_0")
    check("callback xm_mail full+code copy", ok and "<code>482913</code>" in q.text
      and "tap karo, copy ho jayega" in q.text and "Confirm" in q.text)
    _btns = [b for row in q.kb.inline_keyboard for b in row]
    check("callback xm_mail kholo+link buttons",
          any(b.text.startswith("📩 Mail kholo") for b in _btns)
          and any(getattr(b, "url", None) == "https://example.com/confirm?x=1" for b in _btns))
    ok = await bot._xmail_callback(q, ctx, 111, "xm_open_m1")
    check("callback xm_open full mail", ok and "Full mail" in q.text and "482913" in q.text)
    ok = await bot._xmail_callback(q, ctx, 111, "xm_custom")
    check("callback xm_custom awaiting", ok and ctx.user_data.get("awaiting") == "xmail_custom")
    ok = await bot._xmail_callback(q, ctx, 111, "menu_products")
    check("callback non-xmail passthrough", ok is False)

asyncio.run(run_callbacks())

# API base default sahi hai
check("xmail api base /xmail/api", bot.XMAIL_API_BASE.endswith("/xmail/api"), bot.XMAIL_API_BASE)
check("xmail poll interval 30-60", 30 <= bot.XMAIL_POLL_SECONDS <= 60)

# Auto notification poller: baseline par spam nahi, nayi mail aik dafa
_inbox = {"mails": [{"id": "old1", "subject": "Purani mail", "from": "x@y.com"}]}
def fake_api2(path):
    if path.startswith("/random-domains"):
        return {"domains": ["mailflare.pheonixshop.store"]}
    if path.endswith("/?page=1&limit=50"):
        return {"emails": list(_inbox["mails"])}
    if path.endswith("/new1"):
        return {"id": "new1", "subject": "Verify code", "from": "svc@example.com",
                "text": "Your OTP is 998877"}
    raise AssertionError(path)
bot._xmail_api_get = fake_api2
_c = bot.db(); _c.execute("DELETE FROM xmail_addresses WHERE user_id IN (111,222)")
_c.commit(); _c.close()
sent_msgs = []
def fake_send(uid, text):
    sent_msgs.append((uid, text)); return True

pu, pd = bot.xmail_new_address(333)  # baseline: old1 seen, notify nahi
check("poller baseline no spam", bot.xmail_poll_once(fake_send) == 0 and not sent_msgs)
_inbox["mails"].insert(0, {"id": "new1", "subject": "Verify code", "from": "svc@example.com"})
check("poller new mail notify", bot.xmail_poll_once(fake_send) == 1
      and sent_msgs[0][0] == 333 and "998877" in sent_msgs[0][1]
      and "svc@example.com" in sent_msgs[0][1] and "Verify code" in sent_msgs[0][1])
check("poller duplicate no notify", bot.xmail_poll_once(fake_send) == 0 and len(sent_msgs) == 1)

# Send fail ho to seen mark nahi, agli dafa retry
_inbox["mails"].insert(0, {"id": "new1b", "subject": "Verify code", "from": "svc@example.com"})
# new1b detail mock nahi hai, subject se notify hoga; pehle fail, phir success
check("poller send fail retry pending", bot.xmail_poll_once(lambda u, t: False) == 0)
check("poller send fail then success", bot.xmail_poll_once(fake_send) == 1)
check("poller retry duplicate no", bot.xmail_poll_once(fake_send) == 0)

# Lambi body parts mein, har part Telegram limit ke andar
_long = {"subject": "Long", "sender": "s@x.com", "body": ("Line text yahan hai. " * 600)}
_texts = bot.xmail_full_mail_texts("u", "d.com", {}, _long)
check("xmail long body chunks", len(_texts) > 1 and all(len(t) <= 4096 for t in _texts))
# Notification sirf subject nahi, full body + code upar
_notif = bot.xmail_notification_text("u", "d.com", {"subject": "Verify"},
        {"subject": "Verify", "sender": "svc@x.com",
         "html_body": "<p>Code 112233 hai</p><p>Poori tafseel yahan hai dost</p>"})
check("xmail notification full body", "Poori tafseel" in _notif
      and _notif.index("<code>112233</code>") < _notif.index("Poori tafseel"))

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
