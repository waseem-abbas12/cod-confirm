#!/usr/bin/env python3
"""
COD Confirm Queue — micro-SaaS v1
Cash-on-delivery orders ko dispatch se pehle confirm/cancel karne ki queue,
sirf un customers ke liye jinhon ne WhatsApp updates ke liye opt-in diya ho.
Drafts only: owner approve karke khud bhejta hai, kuch auto-send nahi hota.

Python stdlib only: http.server + sqlite3.
Run: python3 app.py   (PORT env, default 8000; COD_DB env for DB path)
"""
import csv
import hashlib
import hmac
import html
import io
import os
import re
import secrets
import sqlite3
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DB = os.environ.get("COD_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "cod-confirm.db"))
PORT = int(os.environ.get("PORT", "8000"))
PRICE = 49

STATUSES = ["pending", "confirmed", "cancelled", "shipped", "delivered", "returned", "no_reply"]
STATUS_LABEL = {
    "pending": "Pending confirm",
    "confirmed": "Confirmed",
    "cancelled": "Cancelled",
    "shipped": "Shipped",
    "delivered": "Delivered",
    "returned": "Returned / RTO",
    "no_reply": "No reply",
}
CANCEL_REASONS = ["Customer cancelled", "Wrong number", "Duplicate order",
                  "Price / delivery charges", "Address incomplete", "No reply after follow-ups", "Other"]


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def db():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = db()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS users(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT UNIQUE NOT NULL,
        pw_hash TEXT NOT NULL,
        store_name TEXT NOT NULL,
        owner_name TEXT NOT NULL,
        phone TEXT DEFAULT '',
        currency TEXT DEFAULT 'PKR',
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS sessions(
        token TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS orders(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        customer TEXT NOT NULL,
        phone TEXT NOT NULL,
        product TEXT NOT NULL,
        qty INTEGER DEFAULT 1,
        amount REAL DEFAULT 0,
        city TEXT DEFAULT '',
        source TEXT DEFAULT 'Manual',
        opt_in INTEGER DEFAULT 0,
        status TEXT DEFAULT 'pending',
        cancel_reason TEXT DEFAULT '',
        notes TEXT DEFAULT '',
        is_sample INTEGER DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS events(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        event_type TEXT NOT NULL,
        note TEXT DEFAULT '',
        created_at TEXT NOT NULL
    );
    """)
    conn.commit()
    conn.close()


def hash_pw(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 120_000).hex()
    return f"{salt}${digest}"


def check_pw(password, stored):
    try:
        salt, _ = stored.split("$", 1)
    except ValueError:
        return False
    return hmac.compare_digest(hash_pw(password, salt), stored)


def esc(value):
    return html.escape(str(value if value is not None else ""), quote=True)


def money(currency, amount):
    return f"{esc(currency)} {float(amount or 0):,.0f}"


def phone_digits(phone):
    return re.sub(r"\D", "", phone or "")


def wa_link(phone, text):
    digits = phone_digits(phone)
    if not digits:
        return ""
    return "https://wa.me/" + digits + "?text=" + urllib.parse.quote(text)


def drafts(user, order):
    """WhatsApp drafts. Sirf opt-in customers ke liye istemal honay hain."""
    store = user["store_name"]
    name = order["customer"]
    product = order["product"]
    qty = order["qty"]
    amount = f"{user['currency']} {float(order['amount'] or 0):,.0f}"
    city = order["city"] or "your city"
    return [
        ("1. Order confirm (pehla message)",
         f"Assalam-o-Alaikum {name}, ye {store} hai. Aap ka COD order mil gaya hai: "
         f"{product} x{qty}, total {amount}, delivery {city}. "
         f"Kya hum ye order confirm kar dein? Reply karein: YES confirm ke liye, NO cancel ke liye. "
         f"Address mein koi tabdeeli ho to yahin bata dein. "
         f"Agar aap WhatsApp updates nahi chahte to STOP likh dein."),
        ("2. Reminder (jawab na aaye to, sirf 1 dafa)",
         f"Assalam-o-Alaikum {name}, {store} se reminder hai: aap ka COD order "
         f"({product} x{qty}, {amount}) confirm honay ka wait kar raha hai. "
         f"YES likhein to hum dispatch kar dein ge, NO likhein to order cancel kar dein ge, "
         f"koi charges nahi. Updates band karne ke liye STOP likh dein."),
        ("3. Address confirm (dispatch se pehle)",
         f"{name}, shukriya. Dispatch se pehle address confirm kar dein: {city}. "
         f"Ghar/office ka mukammal address aur qareebi mashhoor jagah bhej dein taake rider ko asaani ho. "
         f"Cash delivery par {amount} ready rakhein. — {store}"),
        ("4. Cancel save (customer NO kahe to, dabao bilkul nahi)",
         f"Theek hai {name}, koi masla nahi. Cancel karne se pehle sirf ye bata dein: "
         f"kya wajah price hai, delivery time hai, ya galti se order ho gaya tha? "
         f"Agar aap chahein to hum order kuch din hold kar sakte hain, warna abhi cancel kar dete hain. "
         f"Aap ka faisla final hoga. — {store}"),
        ("5. Shipped update",
         f"{name}, aap ka order {store} se dispatch ho gaya hai: {product} x{qty}. "
         f"Delivery par {amount} cash dena hai. Rider call kare to please phone available rakhein. "
         f"Koi masla ho to yahin reply kar dein."),
    ]


OPT_IN_SCRIPTS = [
    ("Checkout page checkbox (sab se behtareen jagah)",
     "☐ Mujhe apne order ki confirmation aur delivery updates WhatsApp par bhejein. "
     "Main kabhi bhi STOP likh kar band kar sakta/sakti hoon."),
    ("Thank-you / order-success page",
     "Order mil gaya! Confirmation ke liye WhatsApp par YES bhejein taake hum aap ka COD order "
     "dispatch se pehle confirm kar saken. Sirf order updates aayengi, spam nahi."),
    ("Parcel insert card",
     "Agli dafa order confirm karna asaan: hamare WhatsApp number par OPTIN likh kar bhejein. "
     "Sirf order aur delivery updates milengi. Band karne ke liye STOP."),
    ("Instagram / Facebook bio line",
     "COD order confirmation WhatsApp par: bio link se order karein aur checkout par WhatsApp updates tick karein."),
]


def layout(title, body, user=None):
    nav = ""
    if user:
        nav = ('<nav><a href="/dashboard">Queue</a> <a href="/orders/new">Add order</a> '
               '<a href="/scripts">Opt-in scripts</a> '
               '<form method="post" action="/logout" style="display:inline">'
               '<button type="submit">Logout</button></form></nav>')
    else:
        nav = '<nav><a href="/login">Login</a> <a class="btn" href="/signup">Start free pilot</a></nav>'
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} — COD Confirm Queue</title>
<style>
body{{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:0;color:#14201a;background:#f7faf7}}
header{{display:flex;justify-content:space-between;align-items:center;padding:16px 5vw;background:#fff;border-bottom:1px solid #dce8dc}}
header a{{color:#0b6b3a;text-decoration:none;font-weight:700}}
nav a{{margin-left:16px;font-weight:600}}
main{{max-width:1040px;margin:0 auto;padding:32px 5vw 64px}}
.hero h1{{font-size:clamp(30px,5vw,52px);line-height:1.05;margin:8px 0}}
.hero p{{font-size:19px;color:#3c4a42;max-width:720px}}
.btn,button{{background:#0b6b3a;color:#fff;border:0;border-radius:10px;padding:11px 18px;font-weight:700;cursor:pointer;text-decoration:none;display:inline-block}}
.btn.secondary,button.secondary{{background:#e7f2e9;color:#0b6b3a}}
.card{{background:#fff;border:1px solid #dce8dc;border-radius:16px;padding:22px;margin:18px 0}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:14px}}
.stat{{font-size:30px;font-weight:800}}
label{{display:block;margin:14px 0 6px;font-weight:650}}
input,select,textarea{{width:100%;box-sizing:border-box;padding:11px;border:1px solid #b9cdb9;border-radius:10px;background:#fff}}
table{{width:100%;border-collapse:collapse;background:#fff}}
th,td{{text-align:left;padding:11px;border-bottom:1px solid #e2ece2;vertical-align:top}}
.badge{{display:inline-block;padding:3px 9px;border-radius:999px;background:#e7f2e9;font-size:13px;font-weight:700}}
.badge.pending{{background:#fff3cd}} .badge.cancelled,.badge.returned{{background:#fde2e2}}
.badge.confirmed,.badge.delivered{{background:#d9f2e2}}
.muted{{color:#5b6b60}} .warn{{background:#fff8e1;border:1px solid #f0d48a;padding:14px;border-radius:12px}}
pre{{white-space:pre-wrap;background:#f2f7f2;padding:14px;border-radius:12px;font-family:inherit}}
.filters a{{margin-right:10px}}
footer{{padding:24px 5vw;color:#5b6b60}}
</style></head><body>
<header><a href="/">COD Confirm Queue</a>{nav}</header>
<main>{body}</main>
<footer>Drafts only — owner approve karke khud bhejta hai. Sirf opt-in customers ko WhatsApp karein. STOP = foran band.</footer>
</body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    # ---------- helpers ----------
    def send_html(self, body, status=200, headers=None):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def redirect(self, path, headers=None):
        self.send_response(303)
        self.send_header("Location", path)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def form(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace")
        parsed = urllib.parse.parse_qs(raw)
        return {k: v[0] for k, v in parsed.items()}

    def current_user(self):
        cookie = self.headers.get("Cookie") or ""
        match = re.search(r"(?:^|;\s*)session=([^;]+)", cookie)
        if not match:
            return None
        conn = db()
        row = conn.execute(
            "SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=?",
            (match.group(1),)).fetchone()
        conn.close()
        return row

    def require_user(self):
        user = self.current_user()
        if not user:
            self.redirect("/login")
            return None
        return user

    def log_event(self, conn, user_id, order_id, event_type, note=""):
        conn.execute("INSERT INTO events(order_id,user_id,event_type,note,created_at) VALUES(?,?,?,?,?)",
                     (order_id, user_id, event_type, note, now()))

    # ---------- GET ----------
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path, qs = parsed.path, urllib.parse.parse_qs(parsed.query)
        user = self.current_user()

        if path == "/":
            body = f"""
            <section class="hero">
              <span class="badge">For COD stores in Pakistan &amp; UAE</span>
              <h1>Confirm every COD order before you pay for dispatch.</h1>
              <p>Ek simple queue: pending orders, WhatsApp confirm/cancel drafts sirf opt-in customers ke liye,
              aur clear numbers — kitne confirm hue, kitne cancel, kitna paisa risk par hai.</p>
              <p><a class="btn" href="/signup">Start 30-day free pilot — no card</a></p>
              <p class="muted"><strong>${PRICE}/month</strong> after the pilot. Cancel anytime.</p>
            </section>
            <div class="grid">
              <div class="card"><div class="stat">1 queue</div><p>Pending, confirmed, cancelled, shipped, returned — sab ek jagah.</p></div>
              <div class="card"><div class="stat">5 drafts</div><p>Confirm, reminder, address, cancel-save aur shipped WhatsApp drafts tayyar.</p></div>
              <div class="card"><div class="stat">Opt-in only</div><p>WhatsApp sirf un customers ko jinhon ne updates ke liye haan kaha ho. STOP = foran band.</p></div>
            </div>
            <div class="card">
              <h2>Example math (fictional, guarantee nahi)</h2>
              <p>Agar ek store roz 20 COD orders bhejta hai aur un mein se 4 wapas aa jate hain,
              to sirf courier/RTO charges hi mahine ke hazaron ban sakte hain.
              Dispatch se pehle confirm karne se fake aur duplicate orders pehle pakray jate hain.
              Aap ke asal numbers aap ke store par depend karte hain — hum koi income ya return-rate guarantee nahi dete.</p>
            </div>
            <div class="card">
              <h2>Honest rules, built in</h2>
              <ul>
                <li>Drafts only — kuch auto-send nahi hota, owner approve karke khud bhejta hai.</li>
                <li>Cold WhatsApp blast bilkul nahi. Sirf order karne walay, opt-in customers.</li>
                <li>Fake urgency, fake scarcity ya dabao wali language nahi.</li>
                <li>Customer NO kahe to order cancel — cancel-save draft bhi dabao ke baghair hai.</li>
              </ul>
            </div>"""
            return self.send_html(layout("Confirm COD orders before dispatch", body, user))

        if path == "/signup":
            body = """
            <h1>Start your free pilot</h1>
            <p class="muted">30 din free, card nahi chahiye. Us ke baad $49/month.</p>
            <form method="post" action="/signup" class="card">
              <label>Store name</label><input name="store_name" required>
              <label>Your name</label><input name="owner_name" required>
              <label>Email</label><input name="email" type="email" required>
              <label>Password</label><input name="password" type="password" required minlength="6">
              <label>WhatsApp number (store ka)</label><input name="phone" placeholder="+92...">
              <label>Currency</label>
              <select name="currency"><option>PKR</option><option>AED</option><option>USD</option></select>
              <p><button type="submit">Create account</button></p>
            </form>"""
            return self.send_html(layout("Signup", body, user))

        if path == "/login":
            body = """
            <h1>Login</h1>
            <form method="post" action="/login" class="card">
              <label>Email</label><input name="email" type="email" required>
              <label>Password</label><input name="password" type="password" required>
              <p><button type="submit">Login</button></p>
            </form>"""
            return self.send_html(layout("Login", body, user))

        if path == "/dashboard":
            user = self.require_user()
            if not user:
                return
            status_filter = (qs.get("status") or ["pending"])[0]
            if status_filter not in STATUSES + ["all"]:
                status_filter = "pending"
            conn = db()
            orders = conn.execute("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC",
                                  (user["id"],)).fetchall()
            conn.close()
            total = len(orders)
            by_status = {s: [o for o in orders if o["status"] == s] for s in STATUSES}
            pending_value = sum(o["amount"] or 0 for o in by_status["pending"])
            confirmed_value = sum(o["amount"] or 0 for o in
                                  by_status["confirmed"] + by_status["shipped"] + by_status["delivered"])
            decided = len(by_status["confirmed"]) + len(by_status["shipped"]) + \
                len(by_status["delivered"]) + len(by_status["cancelled"])
            confirmed_count = len(by_status["confirmed"]) + len(by_status["shipped"]) + len(by_status["delivered"])
            confirm_rate = round(100 * confirmed_count / decided) if decided else 0
            opt_in_count = sum(1 for o in orders if o["opt_in"])
            has_sample = any(o["is_sample"] for o in orders)
            shown = orders if status_filter == "all" else by_status[status_filter]

            rows = "".join(
                f"""<tr><td><a href="/order?id={o['id']}">{esc(o['customer'])}</a>
                {'<span class="badge">fictional sample</span>' if o['is_sample'] else ''}<br>
                <span class="muted">{esc(o['phone'])} · {esc(o['city'])}</span></td>
                <td>{esc(o['product'])} x{o['qty']}<br><span class="muted">{esc(o['source'])}</span></td>
                <td>{money(user['currency'], o['amount'])}</td>
                <td>{'Yes' if o['opt_in'] else '<strong>No</strong>'}</td>
                <td><span class="badge {esc(o['status'])}">{esc(STATUS_LABEL[o['status']])}</span></td></tr>"""
                for o in shown) or '<tr><td colspan="5">Is list mein koi order nahi.</td></tr>'

            filters = " ".join(
                f'<a href="/dashboard?status={s}">{esc(STATUS_LABEL[s])} ({len(by_status[s])})</a>'
                for s in STATUSES) + f' <a href="/dashboard?status=all">All ({total})</a>'

            body = f"""
            <h1>{esc(user['store_name'])} — COD queue</h1>
            {'<div class="warn">Neeche kuch <strong>fictional sample orders</strong> hain sirf demo ke liye. Asal orders add karne se pehle inhein asal data na samjhein.</div>' if has_sample else ''}
            <div class="grid">
              <div class="card"><div class="stat">{len(by_status['pending'])}</div><p>Pending confirm<br>{money(user['currency'], pending_value)} risk par</p></div>
              <div class="card"><div class="stat">{confirmed_count}</div><p>Confirmed / shipped / delivered<br>{money(user['currency'], confirmed_value)}</p></div>
              <div class="card"><div class="stat">{len(by_status['cancelled'])}</div><p>Cancelled<br>dispatch se pehle pakray gaye</p></div>
              <div class="card"><div class="stat">{confirm_rate}%</div><p>Confirm rate<br>{opt_in_count}/{total} customers WhatsApp opt-in</p></div>
            </div>
            <p class="filters">{filters}</p>
            <table><tr><th>Customer</th><th>Product</th><th>Amount</th><th>WhatsApp opt-in</th><th>Status</th></tr>{rows}</table>
            <div class="card">
              <h2>Orders import karein (CSV)</h2>
              <p class="muted">Ek line per order: <code>name,phone,product,qty,amount,city,opt_in</code>
              — opt_in mein <code>yes</code> sirf tab likhein jab customer ne waqai WhatsApp updates ke liye haan kaha ho.</p>
              <form method="post" action="/orders/import">
                <textarea name="csv" rows="5" placeholder="Ali Raza,+923001234567,Running Shoes,1,4999,Lahore,yes"></textarea>
                <p><button type="submit">Import orders</button></p>
              </form>
              <form method="post" action="/sample">
                <button class="secondary" type="submit">Fictional sample orders add karein (demo)</button>
              </form>
            </div>"""
            return self.send_html(layout("COD queue", body, user))

        if path == "/orders/new":
            user = self.require_user()
            if not user:
                return
            body = f"""
            <h1>Add COD order</h1>
            <form method="post" action="/orders" class="card">
              <label>Customer name</label><input name="customer" required>
              <label>WhatsApp / phone number</label><input name="phone" required placeholder="+92...">
              <label>Product</label><input name="product" required>
              <label>Quantity</label><input name="qty" type="number" value="1" min="1">
              <label>Total amount ({esc(user['currency'])}, delivery charges samet)</label>
              <input name="amount" type="number" step="0.01" min="0" required>
              <label>City</label><input name="city">
              <label>Source</label>
              <select name="source"><option>Manual</option><option>Shopify</option><option>WooCommerce</option>
              <option>Instagram</option><option>Facebook</option><option>WhatsApp</option></select>
              <label><input type="checkbox" name="opt_in" value="1" style="width:auto">
              Customer ne WhatsApp order updates ke liye opt-in diya hai</label>
              <p class="muted">Opt-in na ho to is order ke liye WhatsApp draft nahi khulega.
              Pehle checkout/thank-you page se opt-in lein — scripts page par tayyar text hai.</p>
              <label>Notes</label><textarea name="notes" rows="3"></textarea>
              <p><button type="submit">Add to queue</button></p>
            </form>"""
            return self.send_html(layout("Add order", body, user))

        if path == "/order":
            user = self.require_user()
            if not user:
                return
            try:
                order_id = int((qs.get("id") or ["0"])[0])
            except ValueError:
                order_id = 0
            conn = db()
            order = conn.execute("SELECT * FROM orders WHERE id=? AND user_id=?",
                                 (order_id, user["id"])).fetchone()
            events = []
            if order:
                events = conn.execute("SELECT * FROM events WHERE order_id=? ORDER BY id DESC",
                                      (order_id,)).fetchall()
            conn.close()
            if not order:
                return self.send_html(layout("Not found", "<h1>Order nahi mila</h1>", user), 404)

            if order["opt_in"]:
                draft_html = "".join(
                    f"""<div class="card"><h3>{esc(title)}</h3><pre>{esc(text)}</pre>
                    <p><a class="btn" target="_blank" rel="noopener" href="{esc(wa_link(order['phone'], text))}">
                    WhatsApp mein kholein (bhejna aap ke hath mein)</a></p></div>"""
                    for title, text in drafts(user, order))
            else:
                draft_html = """<div class="warn"><strong>WhatsApp opt-in nahi hai.</strong>
                Is customer ko WhatsApp message na bhejein. Pehle checkout, thank-you page ya parcel card se
                opt-in lein — <a href="/scripts">opt-in scripts</a> tayyar hain.
                Tab tak sirf wohi channel istemal karein jis par customer ne khud rabta kiya tha.</div>"""

            reason_options = "".join(f"<option>{esc(r)}</option>" for r in CANCEL_REASONS)
            event_rows = "".join(
                f"<li>{esc(e['created_at'][:16].replace('T', ' '))} — {esc(e['event_type'])} {esc(e['note'])}</li>"
                for e in events) or "<li>Abhi koi action nahi.</li>"

            body = f"""
            <h1>{esc(order['customer'])} {'<span class="badge">fictional sample</span>' if order['is_sample'] else ''}</h1>
            <div class="card">
              <p><strong>{esc(order['product'])} x{order['qty']}</strong> · {money(user['currency'], order['amount'])}
              · {esc(order['city'])} · {esc(order['source'])}</p>
              <p>Phone: {esc(order['phone'])} · WhatsApp opt-in: <strong>{'Yes' if order['opt_in'] else 'No'}</strong>
              · Status: <span class="badge {esc(order['status'])}">{esc(STATUS_LABEL[order['status']])}</span>
              {('· Cancel reason: ' + esc(order['cancel_reason'])) if order['cancel_reason'] else ''}</p>
              <p class="muted">{esc(order['notes'])}</p>
              <form method="post" action="/order/action">
                <input type="hidden" name="id" value="{order['id']}">
                <label>Action</label>
                <select name="action">
                  <option value="confirmed">Mark confirmed</option>
                  <option value="cancelled">Mark cancelled</option>
                  <option value="no_reply">Mark no reply</option>
                  <option value="shipped">Mark shipped</option>
                  <option value="delivered">Mark delivered</option>
                  <option value="returned">Mark returned / RTO</option>
                  <option value="opt_out">Customer ne STOP kaha — opt-out</option>
                  <option value="pending">Wapas pending karein</option>
                </select>
                <label>Cancel reason (sirf cancel par)</label>
                <select name="cancel_reason">{reason_options}</select>
                <p><button type="submit">Save action</button></p>
              </form>
            </div>
            <h2>WhatsApp drafts</h2>
            {draft_html}
            <div class="card"><h2>History</h2><ul>{event_rows}</ul></div>
            <p><a href="/dashboard">← Queue par wapas</a></p>"""
            return self.send_html(layout(f"Order — {order['customer']}", body, user))

        if path == "/scripts":
            user = self.require_user()
            if not user:
                return
            cards = "".join(f'<div class="card"><h3>{esc(t)}</h3><pre>{esc(x)}</pre></div>'
                            for t, x in OPT_IN_SCRIPTS)
            body = f"""
            <h1>WhatsApp opt-in scripts</h1>
            <p>WhatsApp confirmation tabhi kaam karti hai jab customer ne pehle haan kaha ho.
            Ye text apne checkout, thank-you page aur parcel card par lagayein.
            Cold numbers par blast karne se number ban ho sakta hai — wo rasta hum nahi dete.</p>
            {cards}
            <div class="warn">Rules: sirf opt-in customers · ek reminder se zyada nahi ·
            STOP aate hi opt-out mark karein aur dobara message na bhejein ·
            customer NO kahe to order cancel, dabao nahi.</div>"""
            return self.send_html(layout("Opt-in scripts", body, user))

        return self.send_html(layout("Not found", "<h1>Page nahi mila</h1>", user), 404)

    # ---------- POST ----------
    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        form = self.form()

        if path == "/signup":
            email = (form.get("email") or "").strip().lower()
            password = form.get("password") or ""
            if not email or len(password) < 6 or not form.get("store_name") or not form.get("owner_name"):
                return self.send_html(layout("Signup", "<h1>Details mukammal karein</h1>"
                                             "<p>Password kam az kam 6 characters.</p>"), 400)
            conn = db()
            try:
                cur = conn.execute(
                    "INSERT INTO users(email,pw_hash,store_name,owner_name,phone,currency,created_at)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (email, hash_pw(password), form["store_name"].strip(), form["owner_name"].strip(),
                     (form.get("phone") or "").strip(), form.get("currency") or "PKR", now()))
                user_id = cur.lastrowid
            except sqlite3.IntegrityError:
                conn.close()
                return self.send_html(layout("Signup", "<h1>Ye email pehle se hai</h1>"
                                             '<p><a href="/login">Login karein</a></p>'), 400)
            token = secrets.token_urlsafe(32)
            conn.execute("INSERT INTO sessions(token,user_id,created_at) VALUES(?,?,?)",
                         (token, user_id, now()))
            conn.commit(); conn.close()
            return self.redirect("/dashboard",
                                 {"Set-Cookie": f"session={token}; Path=/; HttpOnly; SameSite=Lax"})

        if path == "/login":
            email = (form.get("email") or "").strip().lower()
            conn = db()
            user = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            if not user or not check_pw(form.get("password") or "", user["pw_hash"]):
                conn.close()
                return self.send_html(layout("Login", "<h1>Email ya password ghalat hai</h1>"), 401)
            token = secrets.token_urlsafe(32)
            conn.execute("INSERT INTO sessions(token,user_id,created_at) VALUES(?,?,?)",
                         (token, user["id"], now()))
            conn.commit(); conn.close()
            return self.redirect("/dashboard",
                                 {"Set-Cookie": f"session={token}; Path=/; HttpOnly; SameSite=Lax"})

        if path == "/logout":
            user = self.current_user()
            cookie = self.headers.get("Cookie") or ""
            match = re.search(r"(?:^|;\s*)session=([^;]+)", cookie)
            if match:
                conn = db()
                conn.execute("DELETE FROM sessions WHERE token=?", (match.group(1),))
                conn.commit(); conn.close()
            return self.redirect("/", {"Set-Cookie": "session=; Path=/; Max-Age=0; HttpOnly"})

        user = self.require_user()
        if not user:
            return

        if path == "/orders":
            try:
                qty = max(1, int(form.get("qty") or 1))
                amount = float(form.get("amount") or 0)
            except ValueError:
                return self.send_html(layout("Add order", "<h1>Qty/amount number mein likhein</h1>", user), 400)
            if not form.get("customer") or not form.get("phone") or not form.get("product"):
                return self.send_html(layout("Add order", "<h1>Customer, phone aur product lazmi hain</h1>", user), 400)
            conn = db()
            cur = conn.execute(
                "INSERT INTO orders(user_id,customer,phone,product,qty,amount,city,source,opt_in,"
                "status,notes,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,'pending',?,?,?)",
                (user["id"], form["customer"].strip(), form["phone"].strip(), form["product"].strip(),
                 qty, amount, (form.get("city") or "").strip(), form.get("source") or "Manual",
                 1 if form.get("opt_in") else 0, (form.get("notes") or "").strip(), now(), now()))
            order_id = cur.lastrowid
            self.log_event(conn, user["id"], order_id, "created", "queue mein add hua")
            conn.commit(); conn.close()
            return self.redirect(f"/order?id={order_id}")

        if path == "/orders/import":
            text = form.get("csv") or ""
            conn = db()
            added = 0
            for row in csv.reader(io.StringIO(text)):
                if len(row) < 3 or not row[0].strip():
                    continue
                if row[0].strip().lower() == "name":  # header
                    continue
                name, phone, product = row[0].strip(), row[1].strip(), row[2].strip()
                try:
                    qty = max(1, int(row[3])) if len(row) > 3 and row[3].strip() else 1
                except ValueError:
                    qty = 1
                try:
                    amount = float(row[4]) if len(row) > 4 and row[4].strip() else 0
                except ValueError:
                    amount = 0
                city = row[5].strip() if len(row) > 5 else ""
                opt_in = 1 if len(row) > 6 and row[6].strip().lower() in ("yes", "y", "1", "true") else 0
                cur = conn.execute(
                    "INSERT INTO orders(user_id,customer,phone,product,qty,amount,city,source,opt_in,"
                    "status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,'CSV import',?,'pending',?,?)",
                    (user["id"], name, phone, product, qty, amount, city, opt_in, now(), now()))
                self.log_event(conn, user["id"], cur.lastrowid, "created", "CSV import")
                added += 1
            conn.commit(); conn.close()
            return self.redirect("/dashboard?status=pending")

        if path == "/sample":
            samples = [
                ("Ayesha Khan (fictional)", "+923000000001", "Running Shoes", 1, 4999, "Lahore", 1, "pending"),
                ("Bilal Ahmed (fictional)", "+923000000002", "Wireless Earbuds", 1, 3499, "Karachi", 1, "pending"),
                ("Fatima Noor (fictional)", "+923000000003", "Skin Care Set", 2, 5998, "Islamabad", 1, "confirmed"),
                ("Usman Tariq (fictional)", "+923000000004", "Smart Watch", 1, 8999, "Faisalabad", 0, "cancelled"),
                ("Hira Shahid (fictional)", "+923000000005", "Handbag", 1, 6499, "Rawalpindi", 1, "shipped"),
            ]
            conn = db()
            for name, phone, product, qty, amount, city, opt_in, status in samples:
                cur = conn.execute(
                    "INSERT INTO orders(user_id,customer,phone,product,qty,amount,city,source,opt_in,"
                    "status,cancel_reason,notes,is_sample,created_at,updated_at)"
                    " VALUES(?,?,?,?,?,?,?,'Sample',?,?,?,?,1,?,?)",
                    (user["id"], name, phone, product, qty, amount, city, opt_in, status,
                     "Customer cancelled" if status == "cancelled" else "",
                     "Fictional sample order — demo ke liye.", now(), now()))
                self.log_event(conn, user["id"], cur.lastrowid, "created", "fictional sample")
            conn.commit(); conn.close()
            return self.redirect("/dashboard?status=all")

        if path == "/order/action":
            try:
                order_id = int(form.get("id") or 0)
            except ValueError:
                order_id = 0
            action = form.get("action") or ""
            conn = db()
            order = conn.execute("SELECT * FROM orders WHERE id=? AND user_id=?",
                                 (order_id, user["id"])).fetchone()
            if not order:
                conn.close()
                return self.send_html(layout("Not found", "<h1>Order nahi mila</h1>", user), 404)
            if action == "opt_out":
                conn.execute("UPDATE orders SET opt_in=0, updated_at=? WHERE id=?", (now(), order_id))
                self.log_event(conn, user["id"], order_id, "opt_out", "STOP — WhatsApp band")
            elif action in STATUSES:
                reason = (form.get("cancel_reason") or "") if action == "cancelled" else ""
                conn.execute("UPDATE orders SET status=?, cancel_reason=?, updated_at=? WHERE id=?",
                             (action, reason, now(), order_id))
                self.log_event(conn, user["id"], order_id, action, reason)
            conn.commit(); conn.close()
            return self.redirect(f"/order?id={order_id}")

        return self.send_html(layout("Not found", "<h1>Page nahi mila</h1>", user), 404)


if __name__ == "__main__":
    init_db()
    print(f"COD Confirm Queue on http://localhost:{PORT} (db: {DB})")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
