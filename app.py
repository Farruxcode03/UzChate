import hashlib
import hmac
import os
import random
import time
import uuid
from datetime import datetime
from flask import Flask, jsonify, render_template, request, send_from_directory, session
import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

# Agar HTML faylingiz "index_5.html" bo'lsa, "/" route'da shu faylni ochadi
HTML_FILENAME = "index_5.html" if os.path.exists(os.path.join(BASE_DIR, "index_5.html")) else "index.html"

app = Flask(__name__, template_folder=BASE_DIR)
app.secret_key = os.environ.get("FLASK_SECRET_KEY") or os.urandom(32).hex()

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
BOT_USERNAME = os.environ.get("TELEGRAM_BOT_USERNAME", "FarruxCodeWorkbot").strip().lstrip("@")

# Xotiradagi vaqtinchalik baza (server qayta ishga tushsa tozalanadi; xohlasangiz Supabase/PostgreSQL ulaymiz)
DB = {
    "users": {},           # phone_norm -> user_dict
    "signup_tokens": {},   # token -> pending_dict
    "messages": [],        # list of msg_dict
    "spam_reports": {},    # target_low -> [timestamps]
    "spam_blocks": {},     # target_low -> blocked_until_ts
    "tg_updates_offset": 0,
}


def now_time_str() -> str:
    return datetime.now().strftime("%H:%M")


def normalize_phone(phone: str) -> str:
    digits = "".join(ch for ch in str(phone or "") if ch.isdigit())
    return digits


def normalize_username(username: str) -> str:
    return str(username or "").strip().lstrip("@").lower()


def hash_password(password: str, salt: str | None = None) -> str:
    if not salt:
        salt = os.urandom(16).hex()
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000).hex()
    return f"{salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt, digest = stored.split("$", 1)
        computed = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000).hex()
        return hmac.compare_digest(computed, digest)
    except Exception:
        return False


def find_user_by_login(login_value: str) -> dict | None:
    val = str(login_value or "").strip()
    if not val:
        return None
    p_norm = normalize_phone(val)
    if p_norm and p_norm in DB["users"]:
        return DB["users"][p_norm]
    u_norm = normalize_username(val)
    for u in DB["users"].values():
        if u.get("username", "").lower() == u_norm or u.get("name", "").lower() == val.lower():
            return u
    return None


def public_user_dict(u: dict) -> dict:
    return {
        "id": u["id"],
        "name": u["name"],
        "username": u["username"],
        "phone": u["phone"],
        "bio": u.get("bio", ""),
    }


def send_telegram_message(chat_id: int | str, text: str) -> bool:
    if not BOT_TOKEN or not chat_id:
        return False
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            json={"chat_id": chat_id, "text": text},
            timeout=8,
        )
        return r.status_code == 200
    except Exception:
        return False


def poll_telegram_contacts():
    """Foydalanuvchi botga /start bosib kontakt yuborganda mos tokenni tasdiqlaydi va kodni yuboradi."""
    if not BOT_TOKEN:
        return
    try:
        r = requests.get(
            f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates",
            params={"offset": DB["tg_updates_offset"], "timeout": 1},
            timeout=6,
        )
        if r.status_code != 200:
            return
        data = r.json()
        if not data.get("ok"):
            return

        for upd in data.get("result", []):
            DB["tg_updates_offset"] = upd["update_id"] + 1
            msg = upd.get("message") or {}
            chat_id = (msg.get("chat") or {}).get("id")
            text = (msg.get("text") or "").strip()
            contact = msg.get("contact") or {}

            if text == "/start" and chat_id:
                send_telegram_message(
                    chat_id,
                    f"Salom! @{BOT_USERNAME} ga xush kelibsiz.\n"
                    "Telefon raqamingizni tasdiqlash uchun pastdagi tugma orqali kontaktni yuboring "
                    "yoki raqamingizni yozing (masalan: +998901234567).",
                )
                continue

            raw_phone = contact.get("phone_number") or text
            c_digits = normalize_phone(raw_phone)
            if not c_digits or len(c_digits) < 7:
                continue

            matched_token = None
            for tok in reversed(list(DB["signup_tokens"].values())):
                if normalize_phone(tok.get("phone", "")).endswith(c_digits[-9:]):
                    matched_token = tok
                    break

            if matched_token and chat_id:
                matched_token["verified"] = True
                matched_token["tg_chat_id"] = chat_id
                send_telegram_message(
                    chat_id,
                    f"✅ Raqamingiz tasdiqlandi!\nTasdiqlash kodi: {matched_token['code']}",
                )
    except Exception:
        pass


@app.route("/")
def index():
    return render_template(HTML_FILENAME, bot_username=BOT_USERNAME)


@app.route("/uploads/<path:filename>")
def serve_upload(filename):
    return send_from_directory(UPLOAD_DIR, filename)


@app.route("/api/signup/start", methods=["POST"])
def signup_start():
    poll_telegram_contacts()
    data = request.get_json(silent=True) or {}
    mode = (data.get("mode") or "signup").strip()
    phone = (data.get("phone") or "").strip()
    p_norm = normalize_phone(phone)

    if not p_norm or len(p_norm) < 7:
        return jsonify({"ok": False, "error": "To‘g‘ri telefon raqamini kiriting."}), 400

    if mode == "reset_password":
        if p_norm not in DB["users"]:
            return jsonify({"ok": False, "error": "Bu telefon raqam ro‘yxatdan o‘tmagan."}), 404
        user = DB["users"][p_norm]
        name = user["name"]
        username = user["username"]
    else:
        name = (data.get("name") or "").strip()
        username = normalize_username(data.get("username") or "")
        if not name or not username:
            return jsonify({"ok": False, "error": "Ism, @username va telefon majburiy."}), 400
        if p_norm in DB["users"]:
            return jsonify({"ok": False, "error": "Bu telefon raqam allaqachon ro‘yxatdan o‘tgan (1 raqam = 1 profil)."}), 400
        for u in DB["users"].values():
            if u["username"].lower() == username:
                return jsonify({"ok": False, "error": f"@{username} allaqachon band."}), 400

    code = str(random.randint(100000, 999999))
    token = uuid.uuid4().hex
    # BOT_TOKEN yo'q bo'lsa testni osonlashtirish uchun avtomatik verified=True qilinadi
    auto_verified = not bool(BOT_TOKEN)

    DB["signup_tokens"][token] = {
        "token": token,
        "mode": mode,
        "name": name,
        "username": username,
        "phone": phone,
        "phone_norm": p_norm,
        "code": code,
        "verified": auto_verified,
        "created_at": time.time(),
    }

    return jsonify({
        "ok": True,
        "token": token,
        "bot_url": f"https://t.me/{BOT_USERNAME}",
        "demo_code": None if BOT_TOKEN else code,
    })


@app.route("/api/signup/status/<token>", methods=["GET"])
def signup_status(token):
    poll_telegram_contacts()
    tok = DB["signup_tokens"].get(token)
    if not tok:
        return jsonify({"ok": False, "error": "So‘rov topilmadi."}), 404
    return jsonify({
        "ok": True,
        "verified": bool(tok.get("verified")),
        "demo_code": None if BOT_TOKEN else tok.get("code"),
    })


@app.route("/api/signup/complete", methods=["POST"])
def signup_complete():
    poll_telegram_contacts()
    data = request.get_json(silent=True) or {}
    token = (data.get("token") or "").strip()
    code = (data.get("code") or "").strip()
    password = data.get("password") or ""
    confirm_password = data.get("confirm_password") or ""

    tok = DB["signup_tokens"].get(token)
    if not tok:
        return jsonify({"ok": False, "error": "Tasdiqlash sessiyasi topilmadi."}), 400

    if not code or not hmac.compare_digest(str(tok.get("code", "")), code):
        return jsonify({"ok": False, "error": "Tasdiqlash kodi noto‘g‘ri."}), 400

    if len(password) < 4:
        return jsonify({"ok": False, "error": "Parol kamida 4 belgidan iborat bo‘lishi kerak."}), 400

    if password != confirm_password:
        return jsonify({"ok": False, "error": "Parollar bir xil emas."}), 400

    p_norm = tok["phone_norm"]
    if p_norm in DB["users"]:
        return jsonify({"ok": False, "error": "Bu raqam allaqachon ro‘yxatdan o‘tgan."}), 400

    user = {
        "id": uuid.uuid4().hex[:10],
        "name": tok["name"],
        "username": tok["username"],
        "phone": tok["phone"],
        "bio": "",
        "password_hash": hash_password(password),
        "created_at": time.time(),
    }
    DB["users"][p_norm] = user
    del DB["signup_tokens"][token]

    session["user_phone_norm"] = p_norm
    session["user_name"] = user["name"]

    return jsonify({"ok": True, "user": public_user_dict(user)})


@app.route("/api/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}
    login_val = (data.get("phone") or data.get("name") or "").strip()
    password = data.get("password") or ""

    user = find_user_by_login(login_val)
    if not user or not verify_password(password, user.get("password_hash", "")):
        return jsonify({"ok": False, "error": "Telefon raqam yoki parol noto‘g‘ri."}), 401

    session["user_phone_norm"] = normalize_phone(user["phone"])
    session["user_name"] = user["name"]

    return jsonify({"ok": True, "user": public_user_dict(user)})


@app.route("/api/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"ok": True})


@app.route("/api/password/reset", methods=["POST"])
def reset_password():
    poll_telegram_contacts()
    data = request.get_json(silent=True) or {}
    token = (data.get("token") or "").strip()
    phone = (data.get("phone") or "").strip()
    code = (data.get("code") or "").strip()
    new_password = data.get("new_password") or ""

    p_norm = normalize_phone(phone)
    user = DB["users"].get(p_norm)
    if not user:
        return jsonify({"ok": False, "error": "Telefon raqam topilmadi."}), 404

    tok = DB["signup_tokens"].get(token)
    if not tok or tok.get("phone_norm") != p_norm or not hmac.compare_digest(str(tok.get("code", "")), code):
        return jsonify({"ok": False, "error": "Kod noto‘g‘ri yoki muddati o‘tgan."}), 400

    if len(new_password) < 4:
        return jsonify({"ok": False, "error": "Yangi parol kamida 4 belgi bo‘lishi kerak."}), 400

    user["password_hash"] = hash_password(new_password)
    del DB["signup_tokens"][token]

    session["user_phone_norm"] = p_norm
    session["user_name"] = user["name"]

    return jsonify({"ok": True, "user": public_user_dict(user)})


@app.route("/api/profile", methods=["POST"])
def update_profile():
    data = request.get_json(silent=True) or {}
    new_name = (data.get("name") or "").strip()
    new_username = normalize_username(data.get("username") or "")
    new_bio = (data.get("bio") or "").strip()[:200]

    p_norm = session.get("user_phone_norm")
    user = DB["users"].get(p_norm) if p_norm else None

    if new_username:
        for other_p, u in DB["users"].items():
            if other_p != p_norm and u["username"].lower() == new_username:
                return jsonify({"ok": False, "error": f"@{new_username} allaqachon band."}), 400

    if user:
        if new_name:
            user["name"] = new_name
        if new_username:
            user["username"] = new_username
        user["bio"] = new_bio
        session["user_name"] = user["name"]
        return jsonify({"ok": True, "user": public_user_dict(user)})

    return jsonify({
        "ok": True,
        "user": {
            "id": session.get("user_name") or new_name,
            "name": new_name or session.get("user_name") or "User",
            "username": new_username,
            "phone": "",
            "bio": new_bio,
        },
    })


@app.route("/api/users/search", methods=["GET"])
def search_users():
    q = (request.args.get("q") or "").strip().lower().lstrip("@")
    if not q:
        return jsonify({"ok": True, "users": []})

    matches = []
    for u in DB["users"].values():
        hay = f"{u.get('name', '')} {u.get('username', '')} {u.get('phone', '')}".lower()
        if q in hay:
            matches.append(public_user_dict(u))

    return jsonify({"ok": True, "users": matches[:25]})


@app.route("/api/messages", methods=["GET", "POST"])
def handle_messages():
    if request.method == "GET":
        ttl_raw = request.args.get("ttl", "86400")
        try:
            ttl = int(ttl_raw)
        except ValueError:
            ttl = 86400

        now_ts = time.time()
        filtered = []
        for m in DB["messages"]:
            if ttl > 0 and (now_ts - m["created_at"]) > ttl:
                continue
            filtered.append({
                "id": m["id"],
                "sender": m["sender"],
                "text": m["text"],
                "time": m["time"],
                "edited": m.get("edited", False),
                "reply_to": m.get("reply_to"),
                "media_url": m.get("media_url"),
                "media_type": m.get("media_type"),
            })
        return jsonify({"ok": True, "messages": filtered})

    # POST: yangi xabar yuborish
    sender = (request.form.get("sender") or session.get("user_name") or "").strip()
    text = request.form.get("text") or ""
    reply_to = (request.form.get("reply_to") or "").strip() or None

    if not sender:
        return jsonify({"ok": False, "error": "Yuboruvchi aniqlanmadi."}), 401

    sender_low = sender.lower()
    now_ts = time.time()
    blocked_until = DB["spam_blocks"].get(sender_low, 0)
    if blocked_until > now_ts:
        return jsonify({
            "ok": False,
            "blocked": True,
            "remaining_seconds": int(blocked_until - now_ts),
        }), 403

    media_url = None
    media_type = None
    media_file = request.files.get("media")
    if media_file and media_file.filename:
        ext = os.path.splitext(media_file.filename)[1].lower()[:10]
        safe_name = f"{uuid.uuid4().hex}{ext}"
        save_path = os.path.join(UPLOAD_DIR, safe_name)
        media_file.save(save_path)
        media_url = f"/uploads/{safe_name}"

        mime = (media_file.mimetype or "").lower()
        if mime.startswith("image/") or ext in {".png", ".jpg", ".jpeg", ".gif", ".webp"}:
            media_type = "image"
        elif mime.startswith("video/") or ext in {".mp4", ".webm", ".mov"}:
            media_type = "video"
        else:
            media_type = "audio"

    msg = {
        "id": uuid.uuid4().hex[:12],
        "sender": sender,
        "text": text,
        "time": now_time_str(),
        "created_at": now_ts,
        "edited": False,
        "reply_to": reply_to,
        "media_url": media_url,
        "media_type": media_type,
    }
    DB["messages"].append(msg)
    DB["messages"] = DB["messages"][-500:]

    return jsonify({"ok": True, "message": msg})


@app.route("/api/messages/<msg_id>", methods=["PUT", "DELETE"])
def modify_message(msg_id):
    idx = next((i for i, m in enumerate(DB["messages"]) if m["id"] == msg_id), None)
    if idx is None:
        return jsonify({"ok": False, "error": "Xabar topilmadi."}), 404

    msg = DB["messages"][idx]
    req_sender = ""
    if request.method == "PUT":
        data = request.get_json(silent=True) or {}
        req_sender = (data.get("sender") or session.get("user_name") or "").strip().lower()
        if req_sender and msg["sender"].lower() != req_sender:
            return jsonify({"ok": False, "error": "Faqat o‘z xabaringizni tahrirlashingiz mumkin."}), 403
        msg["text"] = data.get("text", msg["text"])
        msg["edited"] = True
        return jsonify({"ok": True, "message": msg})

    req_sender = (request.args.get("sender") or session.get("user_name") or "").strip().lower()
    if req_sender and msg["sender"].lower() != req_sender:
        return jsonify({"ok": False, "error": "Faqat o‘z xabaringizni o‘chirishingiz mumkin."}), 403

    DB["messages"].pop(idx)
    return jsonify({"ok": True})


@app.route("/api/spam/report", methods=["POST"])
def spam_report():
    data = request.get_json(silent=True) or {}
    target = (data.get("target") or "").strip().lower()
    if not target:
        return jsonify({"ok": False, "error": "Target ko‘rsatilmagan."}), 400

    now_ts = time.time()
    window_sec = 86400
    threshold = 3

    arr = [t for t in DB["spam_reports"].get(target, []) if now_ts - t <= window_sec]
    arr.append(now_ts)
    DB["spam_reports"][target] = arr

    blocked = False
    if len(arr) >= threshold:
        DB["spam_blocks"][target] = now_ts + window_sec
        blocked = True

    remaining = max(0, int(DB["spam_blocks"].get(target, 0) - now_ts))
    return jsonify({
        "ok": True,
        "status": {
            "spam_count_24h": len(arr),
            "threshold": threshold,
            "blocked": blocked,
            "remaining_seconds": remaining,
        },
    })


@app.route("/api/spam/status", methods=["GET"])
def spam_status():
    user = (request.args.get("user") or "").strip().lower()
    now_ts = time.time()
    until = DB["spam_blocks"].get(user, 0)
    if until > now_ts:
        return jsonify({"ok": True, "blocked": True, "remaining_seconds": int(until - now_ts)})
    return jsonify({"ok": True, "blocked": False, "remaining_seconds": 0})


@app.route("/api/spam/dismiss", methods=["POST"])
def spam_dismiss():
    return jsonify({"ok": True})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
