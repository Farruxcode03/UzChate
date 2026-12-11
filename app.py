import os
import secrets
import time
from flask import Flask, jsonify, render_template, request
from flask_cors import CORS

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("FLASK_SECRET_KEY", secrets.token_hex(16))
CORS(app)

ROOMS = {}
MAX_PARTICIPANTS = 6
ROOM_TTL_SECONDS = 6 * 3600


def cleanup_rooms():
    now = time.time()
    expired = [code for code, r in ROOMS.items() if now - r["created_at"] > ROOM_TTL_SECONDS]
    for code in expired:
        del ROOMS[code]


def get_room(code: str, create_if_missing: bool = False):
    cleanup_rooms()
    norm = (code or "").strip().upper()
    if not norm:
        return "", None
    if norm in ROOMS:
        return norm, ROOMS[norm]
    if create_if_missing:
        ROOMS[norm] = {
            "code": norm,
            "created_at": time.time(),
            "participants": {},  # peer_id -> {"name": str, "hand": bool, "joined_at": float}
            "messages": [],      # [{"id": str, "sender": str, "peer_id": str, "text": str, "ts": float}]
            "signals": [],       # [{"id": str, "from": str, "to": str|None, "type": str, "payload": dict, "ts": float}]
        }
        return norm, ROOMS[norm]
    return norm, None


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/room/join", methods=["POST"])
def join_room():
    data = request.get_json(silent=True) or {}
    code = (data.get("code") or "").strip().upper()
    name = (data.get("name") or "").strip() or "Ishtirokchi"
    create = bool(data.get("create", False))

    if not code:
        return jsonify({"error": "Xona kodini kiriting."}), 400

    norm, room = get_room(code, create_if_missing=create)
    if room is None:
        return jsonify({"error": "Xona topilmadi. 'Yangi konferensiya' tugmasini bosing yoki kodni tekshiring."}), 404

    if len(room["participants"]) >= MAX_PARTICIPANTS:
        return jsonify({"error": f"Xona to'la (maksimum {MAX_PARTICIPANTS} kishi)."}), 409

    peer_id = secrets.token_hex(6)
    room["participants"][peer_id] = {
        "name": name,
        "hand": False,
        "joined_at": time.time(),
    }

    # Boshqalarga yangi ishtirokchi kirganini bildirish
    room["signals"].append({
        "id": secrets.token_hex(6),
        "from": peer_id,
        "to": None,
        "type": "peer-joined",
        "payload": {"name": name},
        "ts": time.time(),
    })

    peers = [
        {"peer_id": pid, "name": p["name"], "hand": p["hand"]}
        for pid, p in room["participants"].items()
        if pid != peer_id
    ]

    return jsonify({
        "code": norm,
        "peer_id": peer_id,
        "name": name,
        "peers": peers,
        "messages": room["messages"][-50:],
    })


@app.route("/api/room/leave", methods=["POST"])
def leave_room():
    data = request.get_json(silent=True) or {}
    code = (data.get("code") or "").strip().upper()
    peer_id = (data.get("peer_id") or "").strip()

    norm, room = get_room(code, create_if_missing=False)
    if room and peer_id in room["participants"]:
        del room["participants"][peer_id]
        room["signals"].append({
            "id": secrets.token_hex(6),
            "from": peer_id,
            "to": None,
            "type": "peer-left",
            "payload": {},
            "ts": time.time(),
        })
        if not room["participants"]:
            ROOMS.pop(norm, None)

    return jsonify({"ok": True})


@app.route("/api/room/hand", methods=["POST"])
def toggle_hand():
    data = request.get_json(silent=True) or {}
    code = (data.get("code") or "").strip().upper()
    peer_id = (data.get("peer_id") or "").strip()
    hand = bool(data.get("hand", False))

    _, room = get_room(code, create_if_missing=False)
    if not room or peer_id not in room["participants"]:
        return jsonify({"error": "Xona faol emas."}), 404

    room["participants"][peer_id]["hand"] = hand
    room["signals"].append({
        "id": secrets.token_hex(6),
        "from": peer_id,
        "to": None,
        "type": "hand-state",
        "payload": {"hand": hand, "name": room["participants"][peer_id]["name"]},
        "ts": time.time(),
    })
    return jsonify({"ok": True, "hand": hand})


@app.route("/api/room/chat", methods=["POST"])
def send_chat():
    data = request.get_json(silent=True) or {}
    code = (data.get("code") or "").strip().upper()
    peer_id = (data.get("peer_id") or "").strip()
    text = (data.get("text") or "").strip()

    if not text:
        return jsonify({"error": "Xabar bo'sh bo'lmasin."}), 400

    _, room = get_room(code, create_if_missing=False)
    if not room or peer_id not in room["participants"]:
        return jsonify({"error": "Xona topilmadi."}), 404

    msg = {
        "id": secrets.token_hex(6),
        "sender": room["participants"][peer_id]["name"],
        "peer_id": peer_id,
        "text": text[:2000],
        "ts": time.time(),
    }
    room["messages"].append(msg)
    return jsonify({"ok": True, "message": msg})


@app.route("/api/room/signal", methods=["POST"])
def post_signal():
    data = request.get_json(silent=True) or {}
    code = (data.get("code") or "").strip().upper()
    sender_id = (data.get("from") or "").strip()
    target_id = data.get("to")
    sig_type = (data.get("type") or "").strip()
    payload = data.get("payload") or {}

    _, room = get_room(code, create_if_missing=False)
    if not room or sender_id not in room["participants"]:
        return jsonify({"error": "Xona faol emas."}), 404

    room["signals"].append({
        "id": secrets.token_hex(6),
        "from": sender_id,
        "to": target_id,
        "type": sig_type,
        "payload": payload,
        "ts": time.time(),
    })
    return jsonify({"ok": True})


@app.route("/api/room/poll")
def poll_room():
    code = (request.args.get("code") or "").strip().upper()
    peer_id = (request.args.get("peer_id") or "").strip()
    since_ts = float(request.args.get("since") or 0)

    _, room = get_room(code, create_if_missing=False)
    if not room or peer_id not in room["participants"]:
        return jsonify({"active": False, "peers": [], "messages": [], "signals": [], "now": time.time()})

    peers = [
        {"peer_id": pid, "name": p["name"], "hand": p["hand"]}
        for pid, p in room["participants"].items()
        if pid != peer_id
    ]
    new_messages = [m for m in room["messages"] if m["ts"] > since_ts]
    new_signals = [
        s for s in room["signals"]
        if s["ts"] > since_ts and s["from"] != peer_id and (s["to"] is None or s["to"] == peer_id)
    ]

    cutoff = time.time() - 120
    room["signals"] = [s for s in room["signals"] if s["ts"] > cutoff]

    return jsonify({
        "active": True,
        "peers": peers,
        "messages": new_messages,
        "signals": new_signals,
        "now": time.time(),
    })


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=True)
