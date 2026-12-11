import json
import os
import secrets
import time
from flask import Flask, jsonify, request, send_from_directory
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("FLASK_SECRET_KEY", secrets.token_hex(16))

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
USERS_FILE = os.path.join(BASE_DIR, "users.json")


def load_users():
    if not os.path.exists(USERS_FILE):
        return {}
    try:
        with open(USERS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_users(data):
    with open(USERS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


USERS = load_users()

# SESSIONS[token] = {"username": str, "phone": str, "seen": float}
SESSIONS = {}
MESSAGES = []
SIGNALS = []


def purge_user_sessions(username: str):
    """Bir xil username ga tegishli barcha eski sessiya va signallarni o'chiradi."""
    old_tokens = [t for t, s in SESSIONS.items() if s.get("username") == username]
    for t in old_tokens:
        del SESSIONS[t]
    if old_tokens:
        old_set = set(old_tokens)
        SIGNALS[:] = [
            s for s in SIGNALS
            if s.get("from") not in old_set and s.get("to") not in old_set
        ]


def cleanup():
    now = time.time()
    dead = [t for t, s in SESSIONS.items() if now - s["seen"] > 10]
    for t in dead:
        del SESSIONS[t]
        SIGNALS[:] = [s for s in SIGNALS if s.get("from") != t and s.get("to") != t]
    SIGNALS[:] = [s for s in SIGNALS if now - s["ts"] < 25]
    if len(MESSAGES) > 200:
        del MESSAGES[:-200]


def get_session():
    cleanup()
    token = (request.headers.get("X-Session-Token") or "").strip()
    if not token and request.is_json:
        token = ((request.get_json(silent=True) or {}).get("token") or "").strip()
    if not token:
        token = (request.args.get("token") or "").strip()
    sess = SESSIONS.get(token)
    if not sess:
        return None, None
    sess["seen"] = time.time()
    return token, sess


@app.route("/")
def home():
    return send_from_directory(BASE_DIR, "index.html")


@app.route("/api/register", methods=["POST"])
def register():
    cleanup()
    body = request.get_json(silent=True) or {}
    username = (body.get("username") or "").strip().lower()
    password = body.get("password") or ""
    phone = (body.get("phone") or "").strip()

    if not username or not password or not phone:
        return jsonify({"error": "Username, parol va telefon raqamni to'liq kiriting."}), 400

    if username in USERS:
        return jsonify({"error": "Bu username avval yaratilgan. Qayta yaratilmaydi."}), 409

    for _, info in USERS.items():
        if info.get("phone") == phone:
            return jsonify({"error": "Bu telefon raqam avval ro'yxatdan o'tgan. Qayta yaratilmaydi."}), 409

    USERS[username] = {
        "username": username,
        "password_hash": generate_password_hash(password),
        "phone": phone,
        "created_at": time.time(),
    }
    save_users(USERS)

    purge_user_sessions(username)
    token = secrets.token_hex(12)
    SESSIONS[token] = {"username": username, "phone": phone, "seen": time.time()}
    MESSAGES.append({
        "id": secrets.token_hex(6),
        "sender": "Tizim",
        "kind": "system",
        "text": f"{username} umumiy muloqotga qo'shildi.",
        "ts": time.time(),
    })
    return jsonify({"ok": True, "token": token, "username": username, "phone": phone})


@app.route("/api/login", methods=["POST"])
def login():
    cleanup()
    body = request.get_json(silent=True) or {}
    username = (body.get("username") or "").strip().lower()
    password = body.get("password") or ""
    phone = (body.get("phone") or "").strip()

    user = USERS.get(username)
    if not user or not check_password_hash(user["password_hash"], password):
        return jsonify({"error": "Username yoki parol noto'g'ri."}), 401
    if phone and user.get("phone") != phone:
        return jsonify({"error": "Telefon raqam mos kelmadi."}), 401

    purge_user_sessions(username)
    token = secrets.token_hex(12)
    SESSIONS[token] = {"username": username, "phone": user["phone"], "seen": time.time()}
    return jsonify({"ok": True, "token": token, "username": username, "phone": user["phone"]})


@app.route("/api/logout", methods=["POST"])
def logout():
    body = request.get_json(silent=True) or {}
    token = (request.headers.get("X-Session-Token") or body.get("token") or "").strip()
    if token in SESSIONS:
        del SESSIONS[token]
    SIGNALS[:] = [s for s in SIGNALS if s.get("from") != token and s.get("to") != token]
    return jsonify({"ok": True})


@app.route("/api/public/chat", methods=["POST"])
def public_chat():
    token, sess = get_session()
    if not sess:
        return jsonify({"error": "Sessiya topilmadi."}), 401

    body = request.get_json(silent=True) or {}
    text = (body.get("text") or "").strip()
    kind = (body.get("kind") or "text").strip()
    if not text:
        return jsonify({"error": "Xabar bo'sh bo'lmasin."}), 400

    msg = {
        "id": secrets.token_hex(6),
        "sender": sess["username"],
        "kind": kind,
        "text": text[:2000],
        "ts": time.time(),
    }
    MESSAGES.append(msg)
    return jsonify({"ok": True, "message": msg})


@app.route("/api/public/signal", methods=["POST"])
def public_signal():
    token, sess = get_session()
    if not sess:
        return jsonify({"error": "Sessiya topilmadi."}), 401

    body = request.get_json(silent=True) or {}
    sig = {
        "id": secrets.token_hex(6),
        "from": token,
        "sender": sess["username"],
        "to": body.get("to"),
        "kind": body.get("kind") or "",
        "data": body.get("data") or {},
        "ts": time.time(),
    }
    SIGNALS.append(sig)
    return jsonify({"ok": True})


@app.route("/api/public/poll")
def public_poll():
    token, sess = get_session()
    if not sess:
        return jsonify({"active": False}), 401

    since = float(request.args.get("since") or 0)

    # Har bir username faqat 1 marta chiqishi uchun eng so'nggi sessiyani olamiz
    unique_users = {}
    for t, s in SESSIONS.items():
        uname = s["username"]
        if uname not in unique_users or s["seen"] > unique_users[uname]["seen"]:
            unique_users[uname] = {"id": t, "username": uname, "seen": s["seen"]}

    online = [{"id": v["id"], "username": v["username"]} for v in unique_users.values()]
    msgs = [m for m in MESSAGES if m["ts"] > since]
    sigs = [
        s for s in SIGNALS
        if s["ts"] > since and s["from"] != token and (s["to"] is None or s["to"] == token)
    ]
    return jsonify({
        "active": True,
        "my_id": token,
        "my_username": sess["username"],
        "online": online,
        "messages": msgs,
        "signals": sigs,
        "now": time.time(),
    })


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=True)
