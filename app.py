import os
import random
import string
from datetime import datetime
from flask import Flask, render_template, request, jsonify, session
from flask_cors import CORS
from dotenv import load_dotenv
import requests

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "uzchat_dev_secret_key")
CORS(app)

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
SUPABASE_URL = os.getenv("SUPABASE_URL", "")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "")

# Agar Supabase ulanmagan bo'lsa, vaqtinchalik xotirada ishlaydi
memory_db = {
    "super_admin": None,
    "otp_codes": {},  # { target: code }
    "users": [],
    "groups": {
        "UZ8K4M": {"code": "UZ8K4M", "name": "Toshkent Jamoasi"},
        "SM4P9R": {"code": "SM4P9R", "name": "Samarqand Muloqoti"},
    },
    "messages": [],
}


def generate_code(length=6):
    chars = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(random.choice(chars) for _ in range(length))


def send_telegram_otp(chat_id: str, code: str) -> bool:
    if not TELEGRAM_BOT_TOKEN or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": f"🔐 UzChat tasdiqlash kodingiz: {code}\nKodni hech kimga bermang.",
    }
    try:
        resp = requests.post(url, json=payload, timeout=8)
        return resp.status_code == 200
    except Exception:
        return False


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/health", methods=["GET"])
def health():
    return jsonify({
        "status": "ok",
        "time": datetime.now().strftime("%H:%M:%S"),
        "super_admin_exists": memory_db["super_admin"] is not None,
    })


# 1. Super Admin birinchi kirish / tekshirish
@app.route("/api/admin/auth", methods=["POST"])
def admin_auth():
    data = request.get_json(force=True)
    name = (data.get("name") or "").strip()
    password = data.get("password") or ""

    if not name or len(password) < 4:
        return jsonify({"ok": False, "error": "Ism va kamida 4 belgili parol kiriting."}), 400

    if memory_db["super_admin"] is None:
        memory_db["super_admin"] = {"name": name, "password": password}
        session["role"] = "super_admin"
        session["username"] = name
        return jsonify({"ok": True, "created": True, "name": name})

    sa = memory_db["super_admin"]
    if sa["name"].lower() == name.lower() and sa["password"] == password:
        session["role"] = "super_admin"
        session["username"] = sa["name"]
        return jsonify({"ok": True, "created": False, "name": sa["name"]})

    return jsonify({"ok": False, "error": "Super Admin ismi yoki paroli noto‘g‘ri."}), 401


# 2. OTP yuborish (@FarruxCodeWorkbot yoki Gmail simulyatsiya)
@app.route("/api/otp/send", methods=["POST"])
def send_otp():
    data = request.get_json(force=True)
    channel = data.get("channel", "gmail")
    target = (data.get("target") or "").strip()
    tg_chat_id = (data.get("tg_chat_id") or "").strip()

    if not target:
        return jsonify({"ok": False, "error": "Gmail yoki Telegram ma'lumotini kiriting."}), 400

    code = str(random.randint(100000, 999999))
    memory_db["otp_codes"][target] = code

    sent_via_tg = False
    if channel == "telegram" and tg_chat_id:
        sent_via_tg = send_telegram_otp(tg_chat_id, code)

    return jsonify({
        "ok": True,
        "sent_via_telegram": sent_via_tg,
        # Test rejimi uchun kodni qaytaramiz (productionda olib tashlanadi)
        "demo_code": None if sent_via_tg else code,
    })


# 3. OTP tasdiqlash
@app.route("/api/otp/verify", methods=["POST"])
def verify_otp():
    data = request.get_json(force=True)
    target = (data.get("target") or "").strip()
    code = (data.get("code") or "").strip()

    expected = memory_db["otp_codes"].get(target)
    if expected and expected == code:
        del memory_db["otp_codes"][target]
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "Tasdiqlash kodi noto‘g‘ri."}), 400


# 4. Guruh yaratish
@app.route("/api/groups", methods=["POST"])
def create_group():
    data = request.get_json(force=True)
    name = (data.get("name") or "Yangi Guruh").strip()
    code = generate_code(6)
    while code in memory_db["groups"]:
        code = generate_code(6)

    group = {"code": code, "name": name}
    memory_db["groups"][code] = group
    return jsonify({"ok": True, "group": group})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
