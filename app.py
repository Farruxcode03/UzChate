import hashlib
import hmac
import os
import random
import time
from datetime import datetime
from flask import Flask, render_template, request, jsonify, session
import requests

app = Flask(__name__, template_folder=".")

SECRET_KEY = os.environ.get("FLASK_SECRET_KEY") or os.urandom(32).hex()
app.secret_key = SECRET_KEY
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("RENDER", "").lower() == "true"
    or bool(os.environ.get("FLASK_ENV") == "production"),
)

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
SUPABASE_URL = os.environ.get("SUPABASE_URL", "").strip()
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "").strip()

memory_db = {
    "super_admin": None,
    "otp_codes": {},
    "users": {},
    "groups": {
        "UZ8K4M": {"code": "UZ8K4M", "name": "Toshkent Jamoasi", "created_by": "system"},
        "SM4P9R": {"code": "SM4P9R", "name": "Samarqand Muloqoti", "created_by": "system"},
    },
    "group_messages": {
        "UZ8K4M": [
            {
                "id": "gm-1",
                "sender": "UzChat",
                "role": "system",
                "time": datetime.now().strftime("%H:%M"),
                "text": "UZ8K4M xonasiga xush kelibsiz! Kodni 2-foydalanuvchiga yuboring va jonli yozishingiz mumkin.",
            }
        ],
        "SM4P9R": [],
    },
    "public_messages": [
        {
            "id": "pm-1",
            "sender": "UzChat",
            "role": "system",
            "time": datetime.now().strftime("%H:%M"),
            "text": "UzChat umumiy chatiga xush kelibsiz!",
        }
    ],
    "direct_messages": {},
    "admin_notice": None,
    "rate_limits": {},
}


def hash_password(password: str, salt: str = None) -> str:
    if not salt:
        salt = os.urandom(16).hex()
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
    return f"{salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt, digest = stored.split("$", 1)
        computed = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
        return hmac.compare_digest(computed, digest)
    except Exception:
        return False


def dm_pair_key(user_a: str, user_b: str) -> str:
    pair = sorted([user_a.strip().lower(), user_b.strip().lower()])
    return f"{pair[0]}::{pair[1]}"


def generate_code(length=6) -> str:
    chars = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(random.choice(chars) for _ in range(length))


def is_rate_limited(bucket_key: str, max_calls: int = 25, window_sec: int = 10) -> bool:
    now = time.time()
    arr = [t for t in memory_db["rate_limits"].get(bucket_key, []) if now - t < window_sec]
    if len(arr) >= max_calls:
        memory_db["rate_limits"][bucket_key] = arr
        return True
    arr.append(now)
    memory_db["rate_limits"][bucket_key] = arr
    return False


def send_telegram_otp(chat_id: str, code: str) -> bool:
    if not TELEGRAM_BOT_TOKEN or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": f"UzChat tasdiqlash kodingiz: {code}\nKodni hech kimga bermang.",
    }
    try:
        resp = requests.post(url, json=payload, timeout=8)
        return resp.status_code == 200
    except Exception:
        return False


@app.after_request
def add_security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/health", methods=["GET"])
def health():
    return jsonify({
        "ok": True,
        "time": datetime.now().strftime("%H:%M:%S"),
        "super_admin_exists": memory_db["super_admin"] is not None,
    })


@app.route("/api/admin/auth", methods=["POST"])
def admin_auth():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()[:40]
    password = data.get("password") or ""

    if not name or len(password) < 4:
        return jsonify({"ok": False, "error": "Ism va kamida 4 belgili parol kiriting."}), 400

    if memory_db["super_admin"] is None:
        memory_db["super_admin"] = {
            "name": name,
            "password_hash": hash_password(password),
            "created_at": datetime.now().strftime("%H:%M:%S"),
        }
        session["role"] = "super_admin"
        session["username"] = name
        return jsonify({"ok": True, "created": True, "name": name})

    sa = memory_db["super_admin"]
    if sa["name"].lower() == name.lower() and verify_password(password, sa["password_hash"]):
        session["role"] = "super_admin"
        session["username"] = sa["name"]
        return jsonify({"ok": True, "created": False, "name": sa["name"]})

    return jsonify({"ok": False, "error": "Super Admin ismi yoki paroli noto‘g‘ri."}), 401


@app.route("/api/otp/send", methods=["POST"])
def send_otp():
    ip = request.remote_addr or "unknown"
    if is_rate_limited(f"otp:{ip}", max_calls=8, window_sec=30):
        return jsonify({"ok": False, "error": "Juda ko‘p so‘rov yuborildi. Biroz kuting."}), 429

    data = request.get_json(silent=True) or {}
    channel = (data.get("channel") or "gmail").strip().lower()
    target = (data.get("target") or "").strip()[:120]
    tg_chat_id = (data.get("tg_chat_id") or "").strip()[:40]

    if not target:
        return jsonify({"ok": False, "error": "Gmail yoki Telegram ma'lumotini kiriting."}), 400

    code = str(random.randint(100000, 999999))
    memory_db["otp_codes"][target.lower()] = {
        "code": code,
        "expires_at": time.time() + 300,
    }

    sent_via_tg = False
    if channel == "telegram" and tg_chat_id:
        sent_via_tg = send_telegram_otp(tg_chat_id, code)

    # Faqat Telegram orqali yuborilmagan holatda demo/test kodi qaytariladi
    return jsonify({
        "ok": True,
        "sent_via_telegram": sent_via_tg,
        "code": None if sent_via_tg else code,
    })


@app.route("/api/otp/verify", methods=["POST"])
def verify_otp():
    data = request.get_json(silent=True) or {}
    target = (data.get("target") or "").strip().lower()
    code = (data.get("code") or "").strip()

    entry = memory_db["otp_codes"].get(target)
    if not entry or time.time() > entry["expires_at"]:
        return jsonify({"ok": False, "error": "Kod muddati tugagan yoki topilmadi."}), 400

    if hmac.compare_digest(entry["code"], code):
        del memory_db["otp_codes"][target]
        session["otp_verified_target"] = target
        return jsonify({"ok": True})

    return jsonify({"ok": False, "error": "Tasdiqlash kodi noto‘g‘ri."}), 400


@app.route("/api/users/register", methods=["POST"])
def register_user():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip().lstrip("@").replace(" ", "_")[:32]
    phone = (data.get("phone") or "").strip()[:30]
    gmail = (data.get("gmail") or "").strip().lower()[:100]
    group_code = (data.get("group_code") or "UZ8K4M").strip().upper()[:10]
    device_info = (data.get("device_info") or "Brauzer")[:80]
    gps_consent = bool(data.get("gps_consent"))
    lat = data.get("lat")
    lng = data.get("lng")

    if not username or not phone or not gmail:
        return jsonify({"ok": False, "error": "Username, telefon va Gmail majburiy."}), 400

    if group_code not in memory_db["groups"]:
        group_code = "UZ8K4M"

    user_id = f"u-{username.lower()}"
    existing = memory_db["users"].get(user_id)
    now_str = datetime.now().strftime("%H:%M:%S")

    user_obj = {
        "id": user_id,
        "username": username,
        "phone": phone,
        "gmail": gmail,
        "group_code": group_code,
        "role": "user",
        "online": True,
        "blocked": existing["blocked"] if existing else False,
        "entry_time": now_str,
        "exit_time": "—",
        "last_seen": time.time(),
        "device_info": device_info,
        "gps_consent": gps_consent,
        "lat": lat if gps_consent and isinstance(lat, (int, float)) else None,
        "lng": lng if gps_consent and isinstance(lng, (int, float)) else None,
    }
    memory_db["users"][user_id] = user_obj

    session["role"] = "user"
    session["user_id"] = user_id
    session["username"] = username

    return jsonify({"ok": True, "user": user_obj})


@app.route("/api/groups", methods=["POST"])
def create_group():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "Yangi Guruh").strip()[:60]
    creator = (data.get("creator") or session.get("username") or "mehmon")[:32]
    code = generate_code(6)
    while code in memory_db["groups"]:
        code = generate_code(6)

    group = {"code": code, "name": name, "created_by": creator}
    memory_db["groups"][code] = group
    memory_db["group_messages"].setdefault(code, []).append({
        "id": f"gm-{int(time.time() * 1000)}",
        "sender": "UzChat",
        "role": "system",
        "time": datetime.now().strftime("%H:%M"),
        "text": f"'{name}' guruhi yaratildi. Kod: {code}",
    })
    return jsonify({"ok": True, "group": group})


@app.route("/api/messages", methods=["POST"])
def post_message():
    sender = (session.get("username") or "").strip()
    role = session.get("role") or "user"
    user_id = session.get("user_id")

    if not sender:
        data_fallback = request.get_json(silent=True) or {}
        sender = (data_fallback.get("sender") or "").strip()[:32]
        role = data_fallback.get("role") or "user"
        user_id = data_fallback.get("user_id")

    if not sender:
        return jsonify({"ok": False, "error": "Avval tizimga kiring."}), 401

    if is_rate_limited(f"msg:{sender}", max_calls=20, window_sec=10):
        return jsonify({"ok": False, "error": "Xabar yuborish tezligi cheklangan."}), 429

    if role != "super_admin" and user_id and user_id in memory_db["users"]:
        if memory_db["users"][user_id].get("blocked"):
            return jsonify({"ok": False, "error": "Siz faqat kuzatuvchi rejimidasiz."}), 403

    data = request.get_json(silent=True) or {}
    channel = (data.get("channel") or "group").strip().lower()
    group_code = (data.get("group_code") or "UZ8K4M").strip().upper()
    recipient_username = (data.get("recipient") or "").strip().lstrip("@")
    text = (data.get("text") or "").strip()

    if not text:
        return jsonify({"ok": False, "error": "Bo‘sh xabar yuborib bo‘lmaydi."}), 400
    if len(text) > 1500:
        return jsonify({"ok": False, "error": "Xabar 1500 belgidan oshmasligi kerak."}), 400

    msg = {
        "id": f"m-{int(time.time() * 1000)}-{random.randint(100,999)}",
        "sender": sender,
        "recipient": recipient_username or None,
        "role": role,
        "time": datetime.now().strftime("%H:%M"),
        "text": text,
    }

    if channel == "public":
        memory_db["public_messages"].append(msg)
        memory_db["public_messages"] = memory_db["public_messages"][-200:]
    elif channel == "dm" and recipient_username:
        key = dm_pair_key(sender, recipient_username)
        memory_db["direct_messages"].setdefault(key, []).append(msg)
        memory_db["direct_messages"][key] = memory_db["direct_messages"][key][-200:]
    else:
        if group_code not in memory_db["groups"]:
            group_code = "UZ8K4M"
        memory_db["group_messages"].setdefault(group_code, []).append(msg)
        memory_db["group_messages"][group_code] = memory_db["group_messages"][group_code][-200:]

    return jsonify({"ok": True, "message": msg})


@app.route("/api/sync", methods=["GET"])
def sync_state():
    group_code = (request.args.get("group_code") or "UZ8K4M").strip().upper()
    peer = (request.args.get("peer") or "").strip().lstrip("@")
    me = (request.args.get("me") or session.get("username") or "").strip().lstrip("@")

    if me and f"u-{me.lower()}" in memory_db["users"]:
        u = memory_db["users"][f"u-{me.lower()}"]
        u["last_seen"] = time.time()
        u["online"] = True

    now_ts = time.time()
    users_list = []
    for u in memory_db["users"].values():
        u_copy = dict(u)
        if u_copy.get("online") and now_ts - u_copy.get("last_seen", now_ts) > 45:
            u_copy["online"] = False
            if u_copy.get("exit_time") == "—":
                u_copy["exit_time"] = datetime.now().strftime("%H:%M:%S")
        users_list.append(u_copy)

    dm_list = []
    if me and peer:
        dm_list = memory_db["direct_messages"].get(dm_pair_key(me, peer), [])

    return jsonify({
        "ok": True,
        "groups": memory_db["groups"],
        "group_messages": memory_db["group_messages"].get(group_code, []),
        "public_messages": memory_db["public_messages"],
        "direct_messages": dm_list,
        "users": users_list,
        "admin_notice": memory_db["admin_notice"],
    })


@app.route("/api/admin/action", methods=["POST"])
def admin_action():
    data = request.get_json(silent=True) or {}
    action = (data.get("action") or "").strip()

    if action == "toggle_block":
        target_id = (data.get("user_id") or "").strip()
        u = memory_db["users"].get(target_id)
        if not u:
            return jsonify({"ok": False, "error": "Foydalanuvchi topilmadi."}), 404
        u["blocked"] = not bool(u.get("blocked"))
        return jsonify({"ok": True, "user": u})

    if action == "notice":
        mode = data.get("mode", "mass")
        text = (data.get("text") or "").strip()[:500]
        target_user_id = data.get("target_user_id")
        sender = session.get("username") or "SuperAdmin"
        if not text:
            return jsonify({"ok": False, "error": "Xabar matnini kiriting."}), 400
        memory_db["admin_notice"] = {
            "mode": mode,
            "target_user_id": target_user_id,
            "text": text,
            "time": datetime.now().strftime("%H:%M"),
        }
        if mode == "mass":
            memory_db["public_messages"].append({
                "id": f"adm-{int(time.time() * 1000)}",
                "sender": sender,
                "role": "super_admin",
                "time": datetime.now().strftime("%H:%M"),
                "text": f"[Omaviy xabar] {text}",
            })
        return jsonify({"ok": True, "notice": memory_db["admin_notice"]})

    return jsonify({"ok": False, "error": "Noma'lum amal."}), 400


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
