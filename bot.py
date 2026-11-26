"""Public Telegram bot for AccHub numbers + OTP.

Flow: /start -> choose country -> choose operator -> get number ->
bot auto-checks for OTP every few seconds and sends it when it arrives
(user can also tap "Check OTP" manually).

Stdlib only (no pip installs). Config via environment variables:
  BOT_TOKEN       - Telegram bot token from @BotFather
  ACCHUB_API_KEY  - AccHub Freelancer API key
  OTP_POLL_SECONDS (default 10), OTP_WAIT_MINUTES (default 20)
State is kept in state.json next to this file (per-user active number).
"""
import json
import os
import sys
import time
import threading
import urllib.request
import urllib.parse
import urllib.error

from acchub import AccHubClient, AccHubError

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
ACCHUB_API_KEY = os.environ.get("ACCHUB_API_KEY", "")
POLL_SECONDS = int(os.environ.get("OTP_POLL_SECONDS", "10"))
WAIT_MINUTES = int(os.environ.get("OTP_WAIT_MINUTES", "20"))
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")
TG = f"https://api.telegram.org/bot{BOT_TOKEN}"

client = AccHubClient(ACCHUB_API_KEY) if ACCHUB_API_KEY else None

_lock = threading.Lock()
_state = {"users": {}}  # str(user_id) -> {"phone": str, "seen_otp_ids": [..], "since": ts}
_data_cache = {"ts": 0, "data": None}


def save_state():
    try:
        with open(STATE_FILE, "w") as f:
            json.dump(_state, f)
    except Exception:
        pass


def load_state():
    global _state
    try:
        with open(STATE_FILE) as f:
            _state = json.load(f)
    except Exception:
        _state = {"users": {}}


# ---------------------------------------------------------------- telegram
def tg_call(method, payload=None):
    data = urllib.parse.urlencode(
        {k: (json.dumps(v) if isinstance(v, (dict, list)) else v)
         for k, v in (payload or {}).items()}).encode()
    req = urllib.request.Request(f"{TG}/{method}", data=data)
    try:
        with urllib.request.urlopen(req, timeout=35) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace") if e.fp else ""
        print(f"[tg] {method} HTTP {e.code}: {body[:200]}", flush=True)
        return {"ok": False}
    except Exception as e:
        print(f"[tg] {method} failed: {e}", flush=True)
        return {"ok": False}


def send(chat_id, text, keyboard=None):
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if keyboard:
        payload["reply_markup"] = keyboard
    return tg_call("sendMessage", payload)


def edit(chat_id, msg_id, text, keyboard=None):
    payload = {"chat_id": chat_id, "message_id": msg_id, "text": text, "parse_mode": "HTML"}
    if keyboard:
        payload["reply_markup"] = keyboard
    return tg_call("editMessageText", payload)


def answer_cb(cb_id, text=""):
    return tg_call("answerCallbackQuery", {"callback_query_id": cb_id, "text": text})


def kb(rows):
    return {"inline_keyboard": rows}


def btn(text, data):
    return {"text": text, "callback_data": data}


# ------------------------------------------------------------------- data
def ref_data():
    now = time.time()
    if _data_cache["data"] is None or now - _data_cache["ts"] > 300:
        _data_cache["data"] = client.get_data()
        _data_cache["ts"] = now
    return _data_cache["data"]


def country_keyboard(page=0, per_page=12):
    countries = client.countries(data=ref_data())
    total_pages = max(1, (len(countries) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = countries[page * per_page:(page + 1) * per_page]
    rows = []
    for c in chunk:
        # Live AccHub data uses phone_code (docs examples used dial_code/flag).
        code = c.get("dial_code") or c.get("phone_code") or ""
        if code and not str(code).startswith("+"):
            code = "+" + str(code)
        label = f"{c.get('flag', '')} {c.get('name', '')} ({code})".strip()
        rows.append([btn(label, f"c:{c['id']}:{page}")])
    nav = []
    if page > 0:
        nav.append(btn("⬅️ Prev", f"pg:{page - 1}"))
    if page < total_pages - 1:
        nav.append(btn("Next ➡️", f"pg:{page + 1}"))
    if nav:
        rows.append(nav)
    return kb(rows), len(countries)


def operator_keyboard(country_id):
    data = ref_data()
    ops = client.operators(country_id=country_id, data=data)
    rows = []
    for o in ops:
        price = o.get("price")
        label = o.get("name", "Operator")
        if price not in (None, ""):
            label += f" — {price}"
        rows.append([btn(label, f"o:{country_id}:{o['id']}")])
    rows.append([btn("🔙 Countries", "pg:0")])
    return kb(rows), len(ops)


# ------------------------------------------------------------------- flow
def handle_start(chat_id):
    try:
        keyboard, n = country_keyboard(0)
    except AccHubError as e:
        send(chat_id, f"⚠️ Service error: {e}\nPlease try again later.")
        return
    send(chat_id,
         "👋 <b>Welcome!</b>\n\nGet a phone number and receive OTP messages right here.\n\n"
         f"🌍 Choose a country ({n} available):",
         keyboard)


def handle_country(chat_id, msg_id, country_id):
    try:
        keyboard, n = operator_keyboard(country_id)
    except AccHubError as e:
        edit(chat_id, msg_id, f"⚠️ Service error: {e}")
        return
    if n == 0:
        edit(chat_id, msg_id, "😔 No operators available for this country right now.",
             kb([[btn("🔙 Countries", "pg:0")]]))
        return
    edit(chat_id, msg_id, "📱 Choose an operator:", keyboard)


def handle_operator(chat_id, msg_id, user_id, country_id, operator_id):
    edit(chat_id, msg_id, "⏳ Getting a number for you…")
    try:
        res = client.get_number(country_id, operator_id=operator_id)
    except AccHubError as e:
        if e.status == 429:
            edit(chat_id, msg_id,
                 "😔 Today's number limit is reached. Please try again tomorrow.",
                 kb([[btn("🔙 Countries", "pg:0")]]))
        else:
            edit(chat_id, msg_id, f"⚠️ Could not get a number: {e}",
                 kb([[btn("🔙 Countries", "pg:0")]]))
        return
    phone = res.get("phone_number", "")
    if not phone:
        edit(chat_id, msg_id, "😔 No number available right now. Try another operator.",
             kb([[btn("🔙 Countries", "pg:0")]]))
        return
    with _lock:
        _state["users"][str(user_id)] = {
            "phone": phone, "seen_otp_ids": [], "since": time.time(), "chat_id": chat_id}
        save_state()
    left = res.get("remaining_today")
    extra = f"\n📊 Numbers left today: {left}" if left is not None else ""
    edit(chat_id, msg_id,
         f"✅ <b>Your number:</b> <code>{phone}</code>\n\n"
         f"Use this number, then wait here — the OTP will arrive automatically "
         f"(checking for up to {WAIT_MINUTES} minutes).{extra}",
         kb([[btn("🔍 Check OTP now", "chk")],
             [btn("🔄 Get another number", "pg:0")]]))
    threading.Thread(target=wait_for_otp, args=(user_id,), daemon=True).start()


def check_otp_for(user_id, manual_chat=None):
    """Returns (otp_record or None). Pushes the OTP to the user if new."""
    with _lock:
        u = _state["users"].get(str(user_id))
    if not u:
        return None
    try:
        records = client.get_otp(u["phone"], limit=10)
    except AccHubError:
        return None
    seen = set(u.get("seen_otp_ids", []))
    new = [r for r in records if r.get("id") not in seen]
    if not new:
        return None
    rec = new[0]
    with _lock:
        u["seen_otp_ids"] = list(seen | {r.get("id") for r in new})
        save_state()
    code = rec.get("otp_code", "")
    text = rec.get("sms_text", "")
    send(u["chat_id"],
         f"📩 <b>OTP received!</b>\n\nNumber: <code>{u['phone']}</code>\n"
         f"Code: <code>{code}</code>\n\n{text}",
         kb([[btn("🔄 Get another number", "pg:0")]]))
    return rec


def wait_for_otp(user_id):
    deadline = time.time() + WAIT_MINUTES * 60
    while time.time() < deadline:
        time.sleep(POLL_SECONDS)
        with _lock:
            u = _state["users"].get(str(user_id))
        if not u:  # user moved on / got another number flow resets thread by phone check
            return
        phone_at_start = u["phone"]
        rec = check_otp_for(user_id)
        if rec:
            return
        with _lock:
            u2 = _state["users"].get(str(user_id))
        if not u2 or u2["phone"] != phone_at_start:
            return
    with _lock:
        u = _state["users"].get(str(user_id))
    if u:
        send(u["chat_id"],
             f"⌛ No OTP arrived for <code>{u['phone']}</code> in {WAIT_MINUTES} minutes.\n"
             "You can check once more or get another number.",
             kb([[btn("🔍 Check OTP now", "chk")],
                 [btn("🔄 Get another number", "pg:0")]]))


# ------------------------------------------------------------------ updates
def handle_update(upd):
    if "message" in upd:
        msg = upd["message"]
        chat_id = msg["chat"]["id"]
        text = (msg.get("text") or "").strip()
        if text.startswith("/start"):
            handle_start(chat_id)
        elif text.startswith("/mynumber"):
            with _lock:
                u = _state["users"].get(str(msg["from"]["id"]))
            if u:
                send(chat_id, f"📱 Your active number: <code>{u['phone']}</code>",
                     kb([[btn("🔍 Check OTP now", "chk")]]))
            else:
                send(chat_id, "You have no active number yet. Tap /start to get one.")
        elif text.startswith("/help"):
            send(chat_id, "Tap /start, choose a country and operator, and your number "
                          "will appear here. OTP messages arrive automatically.")
        return

    if "callback_query" in upd:
        cb = upd["callback_query"]
        data = cb.get("data", "")
        chat_id = cb["message"]["chat"]["id"]
        msg_id = cb["message"]["message_id"]
        user_id = cb["from"]["id"]
        answer_cb(cb["id"])
        parts = data.split(":")
        try:
            if parts[0] == "pg":
                keyboard, n = country_keyboard(int(parts[1]))
                edit(chat_id, msg_id, f"🌍 Choose a country ({n} available):", keyboard)
            elif parts[0] == "c":
                handle_country(chat_id, msg_id, parts[1])
            elif parts[0] == "o":
                handle_operator(chat_id, msg_id, user_id, parts[1], parts[2])
            elif parts[0] == "chk":
                rec = check_otp_for(user_id)
                if not rec:
                    send(chat_id, "⌛ No OTP yet for your number. Keep waiting — "
                                  "I'll send it here as soon as it arrives.")
        except AccHubError as e:
            send(chat_id, f"⚠️ Service error: {e}")
        return


def start_health_server():
    """Tiny HTTP endpoint so free web-hosting (e.g. Render free) can run the
    bot as a web service and an uptime pinger can keep it awake."""
    port = int(os.environ.get("PORT", "0"))
    if not port:
        return
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    threading.Thread(target=HTTPServer(("0.0.0.0", port), H).serve_forever,
                     daemon=True).start()
    print(f"Health server on :{port}", flush=True)


def main():
    if not BOT_TOKEN or not ACCHUB_API_KEY:
        print("ERROR: BOT_TOKEN and ACCHUB_API_KEY env vars are required.", flush=True)
        sys.exit(1)
    load_state()
    start_health_server()
    print("Bot started (polling)…", flush=True)
    offset = 0
    while True:
        try:
            res = tg_call("getUpdates", {"offset": offset, "timeout": 30})
            for upd in res.get("result", []):
                offset = upd["update_id"] + 1
                try:
                    handle_update(upd)
                except Exception as e:
                    print(f"[update] error: {e}", flush=True)
        except Exception as e:
            print(f"[poll] error: {e}", flush=True)
            time.sleep(3)


if __name__ == "__main__":
    main()
