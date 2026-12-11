import hashlib
import json
import os
import random
import sqlite3
import string
from datetime import datetime
from urllib.parse import urlparse
import urllib.request

try:
    import psycopg2
    import psycopg2.extras
    HAS_PG = True
except ImportError:
    HAS_PG = False

from flask import Flask, jsonify, request, send_from_directory

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("UZCHAT_DB", os.path.join(BASE_DIR, "uzchat.db"))
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
BOT_TOKEN = os.environ.get("BOT_TOKEN", "8595083453:AAEp_6M7b3rf47cgFqrRtF6T4T_mq5uFdh4")

app = Flask(__name__, static_folder=BASE_DIR, static_url_path="")
OTP_STORE = {}


def is_pg():
    return bool(DATABASE_URL and HAS_PG)


def ph(sql: str) -> str:
    return sql.replace("?", "%s") if is_pg() else sql


class DbCursorWrapper:
    def __init__(self, cur):
        self.cur = cur

    def execute(self, sql, params=()):
        self.cur.execute(ph(sql), params)
        return self

    def fetchone(self):
        row = self.cur.fetchone()
        return dict(row) if row is not None else None

    def fetchall(self):
        rows = self.cur.fetchall()
        return [dict(r) for r in rows]


class DbConnWrapper:
    def __init__(self, conn, pg: bool):
        self.conn = conn
        self.pg = pg

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type:
            self.conn.rollback()
        else:
            self.conn.commit()
        self.conn.close()

    def execute(self, sql, params=()):
        if self.pg:
            cur = self.conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        else:
            cur = self.conn.cursor()
        cur.execute(ph(sql), params)
        return DbCursorWrapper(cur)

    def commit(self):
        self.conn.commit()


def get_db():
    if is_pg():
        url = DATABASE_URL
        if url.startswith("postgres://"):
            url = url.replace("postgres://", "postgresql://", 1)
        parsed = urlparse(url)
        conn = psycopg2.connect(
            dbname=parsed.path.lstrip("/"),
            user=parsed.username,
            password=parsed.password,
            host=parsed.hostname,
            port=parsed.port or 5432,
            sslmode=os.environ.get("PGSSLMODE", "prefer"),
        )
        return DbConnWrapper(conn, True)

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return DbConnWrapper(conn, False)


def hash_password(pw: str) -> str:
    return hashlib.sha256(pw.encode("utf-8")).hexdigest()


def gen_group_code(length: int = 6) -> str:
    chars = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(random.choice(chars) for _ in range(length))


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def short_time() -> str:
    return datetime.now().strftime("%H:%M:%S")


def init_db():
    with get_db() as conn:
        if is_pg():
            conn.execute("""
                CREATE TABLE IF NOT EXISTS super_admin (
                    id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS messages (
                    id SERIAL PRIMARY KEY,
                    scope TEXT NOT NULL,
                    group_code TEXT,
                    sender TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'user',
                    text TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
        else:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS super_admin (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    group_code TEXT,
                    sender TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'user',
                    text TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                phone TEXT NOT NULL,
                gmail TEXT NOT NULL,
                group_code TEXT NOT NULL DEFAULT 'UZ8K4M',
                role TEXT NOT NULL DEFAULT 'user',
                online INTEGER NOT NULL DEFAULT 1,
                blocked INTEGER NOT NULL DEFAULT 0,
                entry_time TEXT NOT NULL,
                exit_time TEXT NOT NULL DEFAULT '—',
                device_info TEXT NOT NULL,
                gps_consent INTEGER NOT NULL DEFAULT 0,
                lat REAL,
                lng REAL,
                notice TEXT NOT NULL DEFAULT ''
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS groups_table (
                code TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                created_by TEXT NOT NULL DEFAULT 'system'
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS admin_notices (
                id INTEGER PRIMARY KEY,
                mode TEXT NOT NULL,
                target_user_id TEXT,
                text TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)

        for code, name, creator in [
            ("UZ8K4M", "Toshkent Jamoasi", "system"),
            ("SM4P9R", "Samarqand Muloqoti", "system"),
        ]:
            if not conn.execute("SELECT code FROM groups_table WHERE code = ?", (code,)).fetchone():
                conn.execute(
                    "INSERT INTO groups_table (code, name, created_by) VALUES (?, ?, ?)",
                    (code, name, creator),
                )

        if conn.execute("SELECT COUNT(*) AS cnt FROM messages").fetchone()["cnt"] == 0:
            conn.execute(
                "INSERT INTO messages (scope, group_code, sender, role, text, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                ("public", None, "UzChat", "system", "UzChat umumiy chatiga xush kelibsiz!", short_time()),
            )
            conn.execute(
                "INSERT INTO messages (scope, group_code, sender, role, text, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                ("group", "UZ8K4M", "UzChat", "system", "UZ8K4M guruhiga xush kelibsiz!", short_time()),
            )


def serialize_state():
    with get_db() as conn:
        sa_row = conn.execute("SELECT id, name, created_at FROM super_admin LIMIT 1").fetchone()
        super_admin = sa_row if sa_row else None

        user_rows = conn.execute("SELECT * FROM users ORDER BY entry_time DESC").fetchall()
        users = [
            {
                "id": r["id"],
                "username": r["username"],
                "phone": r["phone"],
                "gmail": r["gmail"],
                "groupCode": r["group_code"],
                "role": r["role"],
                "online": bool(r["online"]),
                "blocked": bool(r["blocked"]),
                "entryTime": r["entry_time"],
                "exitTime": r["exit_time"],
                "deviceInfo": r["device_info"],
                "gpsConsent": bool(r["gps_consent"]),
                "lat": r["lat"],
                "lng": r["lng"],
                "notice": r["notice"],
            }
            for r in user_rows
        ]

        group_rows = conn.execute("SELECT code, name, created_by FROM groups_table").fetchall()
        groups = {}
        group_messages = {}
        for g in group_rows:
            code = g["code"]
            groups[code] = {"code": code, "name": g["name"], "createdBy": g["created_by"]}
            group_messages[code] = []

        pub_rows = conn.execute(
            "SELECT id, sender, role, text, created_at AS time FROM messages WHERE scope = 'public' ORDER BY id ASC"
        ).fetchall()
        public_messages = [
            {"id": str(m["id"]), "sender": m["sender"], "role": m["role"], "time": m["time"], "text": m["text"]}
            for m in pub_rows
        ]

        grp_rows = conn.execute(
            "SELECT id, group_code, sender, role, text, created_at AS time FROM messages WHERE scope = 'group' ORDER BY id ASC"
        ).fetchall()
        for gm in grp_rows:
            gcode = gm["group_code"]
            if gcode in group_messages:
                group_messages[gcode].append({
                    "id": str(gm["id"]),
                    "sender": gm["sender"],
                    "role": gm["role"],
                    "time": gm["time"],
                    "text": gm["text"],
                })

        notice_row = conn.execute("SELECT mode, target_user_id, text, created_at FROM admin_notices WHERE id = 1").fetchone()
        last_notice = (
            {
                "mode": notice_row["mode"],
                "targetUserId": notice_row["target_user_id"],
                "text": notice_row["text"],
                "time": notice_row["created_at"],
            }
            if notice_row
            else None
        )

    return {
        "dbEngine": "postgresql" if is_pg() else "sqlite",
        "superAdmin": super_admin,
        "groups": groups,
        "users": users,
        "groupMessages": group_messages,
        "publicMessages": public_messages,
        "lastAdminNotice": last_notice,
    }


@app.route("/")
def serve_index():
    return send_from_directory(BASE_DIR, "index.html")


@app.route("/api/health")
def api_health():
    return jsonify({"ok": True, "dbEngine": "postgresql" if is_pg() else "sqlite", "time": now_str()})


@app.route("/api/state")
def api_state():
    return jsonify(serialize_state())


@app.route("/api/super-admin/register", methods=["POST"])
def api_sa_register():
    data = request.get_json(force=True) or {}
    name = (data.get("name") or "").strip()
    password = data.get("password") or ""
    if not name or len(password) < 4:
        return jsonify({"ok": False, "error": "Ism va kamida 4 belgili parol majburiy."}), 400

    with get_db() as conn:
        if conn.execute("SELECT id FROM super_admin LIMIT 1").fetchone():
            return jsonify({"ok": False, "error": "Super Admin allaqachon mavjud."}), 400
        conn.execute(
            "INSERT INTO super_admin (name, password_hash, created_at) VALUES (?, ?, ?)",
            (name, hash_password(password), now_str()),
        )

    return jsonify({"ok": True, "superAdmin": {"name": name}, "state": serialize_state()})


@app.route("/api/super-admin/login", methods=["POST"])
def api_sa_login():
    data = request.get_json(force=True) or {}
    name = (data.get("name") or "").strip()
    password = data.get("password") or ""
    with get_db() as conn:
        row = conn.execute("SELECT * FROM super_admin LIMIT 1").fetchone()
        if not row or row["name"].lower() != name.lower() or row["password_hash"] != hash_password(password):
            return jsonify({"ok": False, "error": "Super Admin ismi yoki paroli noto‘g‘ri."}), 401

    return jsonify({"ok": True, "superAdmin": {"name": row["name"]}, "state": serialize_state()})


@app.route("/api/otp/send", methods=["POST"])
def api_otp_send():
    data = request.get_json(force=True) or {}
    channel = (data.get("channel") or "gmail").strip()
    gmail = (data.get("gmail") or "").strip()
    tg_chat_id = (data.get("telegramChatId") or data.get("telegram_chat_id") or "").strip()

    if channel == "gmail" and not gmail:
        return jsonify({"ok": False, "error": "Gmail manzili majburiy."}), 400

    code = "".join(random.choices(string.digits, k=6))
    key = f"{channel}:{tg_chat_id or gmail or 'tg'}"
    OTP_STORE[key] = code

    tg_sent = False
    if channel == "telegram" and tg_chat_id and BOT_TOKEN:
        try:
            payload = json.dumps({
                "chat_id": tg_chat_id,
                "text": f"UzChat (@FarruxCodeWorkbot) tasdiqlash kodi: {code}"
            }).encode("utf-8")
            req = urllib.request.Request(
                f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                tg_sent = (resp.status == 200)
        except Exception:
            tg_sent = False

    return jsonify({"ok": True, "key": key, "channel": channel, "tgSent": tg_sent, "code": code})


@app.route("/api/otp/verify", methods=["POST"])
def api_otp_verify():
    data = request.get_json(force=True) or {}
    key = (data.get("key") or "").strip()
    code = (data.get("code") or "").strip()
    if key and OTP_STORE.get(key) == code:
        OTP_STORE.pop(key, None)
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "OTP kod noto‘g‘ri."}), 400


@app.route("/api/users/onboard", methods=["POST"])
def api_user_onboard():
    data = request.get_json(force=True) or {}
    username = (data.get("username") or "").strip().lstrip("@").replace(" ", "_")
    phone = (data.get("phone") or "").strip()
    gmail = (data.get("gmail") or "").strip()
    group_code = (data.get("groupCode") or "UZ8K4M").strip().upper()
    gps_consent = 1 if data.get("gpsConsent") else 0
    device_info = (data.get("deviceInfo") or "Brauzer").strip()
    lat = data.get("lat")
    lng = data.get("lng")

    if not username or not phone or not gmail:
        return jsonify({"ok": False, "error": "Username, telefon raqami va Gmail majburiy."}), 400

    with get_db() as conn:
        if not conn.execute("SELECT code FROM groups_table WHERE code = ?", (group_code,)).fetchone():
            group_code = "UZ8K4M"

        existing = conn.execute("SELECT * FROM users WHERE lower(username) = lower(?)", (username,)).fetchone()
        if existing:
            user_id = existing["id"]
            conn.execute(
                """
                UPDATE users
                SET phone = ?, gmail = ?, group_code = ?, online = 1,
                    entry_time = ?, exit_time = '—', device_info = ?,
                    gps_consent = ?, lat = COALESCE(?, lat), lng = COALESCE(?, lng)
                WHERE id = ?
                """,
                (phone, gmail, group_code, short_time(), device_info, gps_consent, lat, lng, user_id),
            )
        else:
            user_id = f"u-{int(datetime.now().timestamp() * 1000)}"
            default_lat = float(lat) if lat is not None else (41.314 + random.uniform(-0.01, 0.01) if gps_consent else None)
            default_lng = float(lng) if lng is not None else (69.245 + random.uniform(-0.01, 0.01) if gps_consent else None)
            conn.execute(
                """
                INSERT INTO users (
                    id, username, phone, gmail, group_code, role, online, blocked,
                    entry_time, exit_time, device_info, gps_consent, lat, lng, notice
                ) VALUES (?, ?, ?, ?, ?, 'user', 1, 0, ?, '—', ?, ?, ?, ?, '')
                """,
                (user_id, username, phone, gmail, group_code, short_time(), device_info, gps_consent, default_lat, default_lng),
            )

    return jsonify({"ok": True, "userId": user_id, "state": serialize_state()})


@app.route("/api/users/gps", methods=["POST"])
def api_user_gps():
    data = request.get_json(force=True) or {}
    user_id = data.get("userId")
    lat = data.get("lat")
    lng = data.get("lng")
    if not user_id or lat is None or lng is None:
        return jsonify({"ok": False, "error": "userId, lat, lng majburiy."}), 400

    with get_db() as conn:
        if not conn.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone():
            return jsonify({"ok": False, "error": "Foydalanuvchi topilmadi."}), 404
        conn.execute(
            "UPDATE users SET gps_consent = 1, lat = ?, lng = ?, online = 1 WHERE id = ?",
            (float(lat), float(lng), user_id),
        )

    return jsonify({"ok": True, "state": serialize_state()})


@app.route("/api/users/logout", methods=["POST"])
def api_user_logout():
    data = request.get_json(force=True) or {}
    user_id = data.get("userId")
    if user_id:
        with get_db() as conn:
            conn.execute("UPDATE users SET online = 0, exit_time = ? WHERE id = ?", (short_time(), user_id))
    return jsonify({"ok": True, "state": serialize_state()})


@app.route("/api/users/<user_id>/toggle-block", methods=["POST"])
def api_toggle_block(user_id):
    with get_db() as conn:
        row = conn.execute("SELECT id, blocked FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "Foydalanuvchi topilmadi."}), 404
        new_blocked = 0 if row["blocked"] else 1
        conn.execute("UPDATE users SET blocked = ? WHERE id = ?", (new_blocked, user_id))

    return jsonify({"ok": True, "blocked": bool(new_blocked), "state": serialize_state()})


@app.route("/api/admin/message", methods=["POST"])
def api_admin_message():
    data = request.get_json(force=True) or {}
    mode = (data.get("mode") or "mass").strip()
    target_user_id = data.get("targetUserId")
    text = (data.get("text") or "").strip()
    sender = (data.get("sender") or "super_admin").strip()
    if not text:
        return jsonify({"ok": False, "error": "Xabar matni bo‘sh."}), 400

    t_now = short_time()
    with get_db() as conn:
        if conn.execute("SELECT id FROM admin_notices WHERE id = 1").fetchone():
            conn.execute(
                "UPDATE admin_notices SET mode = ?, target_user_id = ?, text = ?, created_at = ? WHERE id = 1",
                (mode, target_user_id, text, t_now),
            )
        else:
            conn.execute(
                "INSERT INTO admin_notices (id, mode, target_user_id, text, created_at) VALUES (1, ?, ?, ?, ?)",
                (mode, target_user_id, text, t_now),
            )
        if target_user_id:
            conn.execute("UPDATE users SET notice = ? WHERE id = ?", (text, target_user_id))
        else:
            conn.execute("UPDATE users SET notice = ?", (text,))
        if mode == "mass":
            conn.execute(
                "INSERT INTO messages (scope, group_code, sender, role, text, created_at) VALUES ('public', NULL, ?, 'super_admin', ?, ?)",
                (sender, f"[Omaviy xabar] {text}", t_now),
            )

    return jsonify({"ok": True, "state": serialize_state()})


@app.route("/api/groups", methods=["POST"])
def api_create_group():
    data = request.get_json(force=True) or {}
    name = (data.get("name") or "Yangi Guruh").strip()
    created_by = (data.get("createdBy") or "user").strip()
    user_id = data.get("userId")

    with get_db() as conn:
        if user_id:
            u = conn.execute("SELECT blocked FROM users WHERE id = ?", (user_id,)).fetchone()
            if u and u["blocked"]:
                return jsonify({"ok": False, "error": "Faqat kuzatuvchi rejimida guruh yaratib bo‘lmaydi."}), 403
        code = gen_group_code(6)
        while conn.execute("SELECT code FROM groups_table WHERE code = ?", (code,)).fetchone():
            code = gen_group_code(6)
        conn.execute("INSERT INTO groups_table (code, name, created_by) VALUES (?, ?, ?)", (code, name, created_by))
        conn.execute(
            "INSERT INTO messages (scope, group_code, sender, role, text, created_at) VALUES ('group', ?, 'UzChat', 'system', ?, ?)",
            (code, f'"{name}" guruhi yaratildi. Guruh kodi: {code}', short_time()),
        )
        if user_id:
            conn.execute("UPDATE users SET group_code = ? WHERE id = ?", (code, user_id))

    return jsonify({"ok": True, "code": code, "state": serialize_state()})


@app.route("/api/groups/join", methods=["POST"])
def api_join_group():
    data = request.get_json(force=True) or {}
    code = (data.get("code") or "").strip().upper()
    user_id = data.get("userId")
    if not code:
        return jsonify({"ok": False, "error": "Guruh kodini kiriting."}), 400

    with get_db() as conn:
        grp = conn.execute("SELECT * FROM groups_table WHERE code = ?", (code,)).fetchone()
        if not grp:
            return jsonify({"ok": False, "error": f'"{code}" kodli guruh topilmadi.'}), 404
        if user_id:
            conn.execute("UPDATE users SET group_code = ? WHERE id = ?", (code, user_id))

    return jsonify({"ok": True, "code": code, "group": dict(grp), "state": serialize_state()})


@app.route("/api/messages", methods=["POST"])
def api_send_message():
    data = request.get_json(force=True) or {}
    scope = (data.get("scope") or "group").strip()
    group_code = (data.get("groupCode") or "UZ8K4M").strip().upper()
    sender = (data.get("sender") or "user").strip()
    role = (data.get("role") or "user").strip()
    text = (data.get("text") or "").strip()
    user_id = data.get("userId")

    if not text:
        return jsonify({"ok": False, "error": "Xabar matni bo‘sh."}), 400

    with get_db() as conn:
        if user_id:
            u = conn.execute("SELECT blocked FROM users WHERE id = ?", (user_id,)).fetchone()
            if u and u["blocked"]:
                return jsonify({"ok": False, "error": "Siz faqat kuzatuvchi rejimidasiz."}), 403

        conn.execute(
            "INSERT INTO messages (scope, group_code, sender, role, text, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (scope, group_code if scope == "group" else None, sender, role, text, short_time()),
        )

    return jsonify({"ok": True, "state": serialize_state()})


@app.route("/api/demo/simulate-movement", methods=["POST"])
def api_simulate_movement():
    with get_db() as conn:
        rows = conn.execute("SELECT id, lat, lng FROM users WHERE gps_consent = 1 AND lat IS NOT NULL AND lng IS NOT NULL").fetchall()
        for r in rows:
            conn.execute(
                "UPDATE users SET lat = ?, lng = ? WHERE id = ?",
                (round(float(r["lat"]) + random.uniform(-0.006, 0.006), 6), round(float(r["lng"]) + random.uniform(-0.006, 0.006), 6), r["id"]),
            )
    return jsonify({"ok": True, "state": serialize_state()})


@app.route("/api/demo/reset", methods=["POST"])
def api_demo_reset():
    with get_db() as conn:
        conn.execute("DELETE FROM super_admin")
        conn.execute("DELETE FROM users")
        conn.execute("DELETE FROM messages")
        conn.execute("DELETE FROM groups_table")
        conn.execute("DELETE FROM admin_notices")
    init_db()
    return jsonify({"ok": True, "state": serialize_state()})


init_db()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=True)
