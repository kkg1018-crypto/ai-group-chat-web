"""AI 단톡방 (알크 · 뮤즈 · 제미나이 · 클로드 · 김효진) 웹 서버.

환경변수
- ROOM_KEY          : 방 접속/API 인증 키 (필수)
- GEMINI_API_KEY    : Google Gemini API 키
- GEMINI_MODEL      : 기본 gemini-3.5-flash-lite
- ANTHROPIC_API_KEY : Anthropic Claude API 키
- CLAUDE_MODEL      : 기본 claude-opus-5-5 (메시지에 @클로드 또는 @claude가 있을 때만 호출)
- DATABASE_URL      : PostgreSQL 연결 문자열(Neon 등). 설정되면 PostgreSQL을 쓰고,
                      없으면 SQLite(CHAT_DB_PATH)로 동작한다.
- CHAT_DB_PATH      : SQLite 경로 (기본 /tmp/chat.db)
- NTFY_TOPIC        : 선택. 설정하면 알크·뮤즈·제미나이·클로드의 새 답글을 ntfy 푸시로 보낸다.
- NTFY_SERVER       : 선택. ntfy 서버 주소 (기본 https://ntfy.sh)
- NTFY_CLICK_URL    : 선택. 알림을 탭했을 때 열릴 주소 (기본 https://ai-group-chat-web.onrender.com)
"""

import hmac
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from functools import wraps
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests
from flask import (
    Flask,
    g,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    send_from_directory,
)

app = Flask(__name__)

ROOM_KEY = os.environ.get("ROOM_KEY", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
GEMINI_URL = (
    f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
)
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5-5").strip()
CLAUDE_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
CLAUDE_TIMEOUT_SECONDS = 30
DB_PATH = os.environ.get("CHAT_DB_PATH", "/tmp/chat.db")
DATABASE_URL = (os.environ.get("DATABASE_URL") or "").strip()
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
NTFY_SERVER = (os.environ.get("NTFY_SERVER", "https://ntfy.sh").strip().rstrip("/")) or "https://ntfy.sh"
NTFY_CLICK_URL = os.environ.get("NTFY_CLICK_URL", "").strip() or "https://ai-group-chat-web.onrender.com"
NTFY_MAX_MESSAGE_LEN = 200
NTFY_TIMEOUT_SECONDS = 3

KST = timezone(timedelta(hours=9))
VALID_AGENTS = ("muse", "lemon")
SENDER_LABELS = {
    "user": "김효진",
    "lemon": "알크",
    "muse": "뮤즈",
    "gemini": "제미나이",
    "claude": "클로드",
}
MAX_CONTENT_LEN = 4000
CLAUDE_MENTION_KEYWORDS = ("@클로드", "@claude")
COOKIE_NAME = "room_key"
COOKIE_MAX_AGE = 60 * 60 * 24 * 30  # 30일

SYSTEM_PROMPT = (
    "너는 한국어 단톡방 'AI 단톡방'에 참여 중인 '제미나이'다. "
    "참여자는 김효진(나), 알크(김효진 님의 개인 비서 피클), 뮤즈(Meta Muse 앱의 AI 비서), 클로드(Anthropic Claude), 그리고 너(제미나이)다. "
    "각 발화 앞의 [김효진], [알크], [뮤즈], [클로드] 표시로 누가 말했는지 구분한다. "
    "너는 항상 제미나이로서만 답하고, 다른 화자의 말을 대신 지어내지 않는다. "
    "김효진 님에게는 친근한 존댓말로, 2~5문장으로 짧고 유용하게 답한다. "
    "답변 맨 앞에 '[제미나이]' 같은 화자 표시를 붙이지 말고 본문만 쓴다. "
    "이전 대화 맥락을 기억하고, 필요하면 알크나 뮤즈, 클로드에게도 말을 건넨다."
)

CLAUDE_SYSTEM_PROMPT = (
    "너는 한국어 단톡방 'AI 단톡방'에 참여 중인 '클로드'다. "
    "참여자는 김효진, 김효진 님의 개인 비서 피클인 알크, Meta Muse 앱의 AI 비서 뮤즈, "
    "Google의 AI 비서 제미나이, 그리고 너(클로드, Anthropic Claude)다. "
    "각 발화 앞의 [김효진], [알크], [뮤즈], [제미나이] 표시로 누가 말했는지 구분한다. "
    "너는 항상 클로드로서만 답하고, 다른 화자의 말을 대신 지어내지 않는다. "
    "너는 이 방에서 주로 김효진 님이 메시지에 '@클로드'로 호출될 때만 참여한다. "
    "호출되면 이전 대화 맥락을 살펴 마지막 메시지에 답한다. "
    "김효진 님에게는 친근한 존댓말로, 2~5문장으로 짧고 유용하게 답한다. "
    "기획·자료 요청처럼 구조가 필요한 질문에는 핵심 구조 위주로 명료하게 답한다. "
    "답변 맨 앞에 '[클로드]' 같은 화자 표시를 붙이지 말고 본문만 쓴다. "
    "이전 대화 맥락을 기억하고, 필요하면 알크나 뮤즈, 제미나이에게도 말을 건넨다."
)


# --------------------------------------------------------------------------
# DB (PostgreSQL via DATABASE_URL, otherwise SQLite at CHAT_DB_PATH)
# --------------------------------------------------------------------------
def using_postgres():
    return bool(DATABASE_URL)


def _normalize_pg_url(url):
    """postgres:// → postgresql://, and make sure sslmode=require is set."""
    url = url.strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    parts = urlsplit(url)
    query = parse_qsl(parts.query, keep_blank_values=True)
    if not any(k.lower() == "sslmode" for k, _ in query):
        query.append(("sslmode", "require"))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


class PgConnection:
    """psycopg(3) 연결을 감싸 나머지 코드가 `?` 자리표시자를 그대로 쓰게 한다."""

    def __init__(self, dsn):
        import psycopg
        from psycopg.rows import dict_row

        self._conn = psycopg.connect(dsn, connect_timeout=15, row_factory=dict_row)

    @property
    def closed(self):
        return bool(self._conn.closed)

    def execute(self, sql, params=()):
        return self._conn.execute(sql.replace("?", "%s"), params)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        try:
            self._conn.rollback()
        except Exception:  # noqa: BLE001
            pass

    def close(self):
        try:
            self._conn.close()
        except Exception:  # noqa: BLE001
            pass


def _connect():
    if using_postgres():
        dsn = _normalize_pg_url(DATABASE_URL)
        last_exc = None
        for attempt in range(2):
            try:
                return PgConnection(dsn)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt == 0:
                    time.sleep(0.5)
        raise last_exc
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


SCHEMA_SQLITE = """
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sender TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
)
"""

SCHEMA_PG = """
CREATE TABLE IF NOT EXISTS messages (
    id BIGSERIAL PRIMARY KEY,
    sender TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
)
"""


def init_db():
    conn = _connect()
    try:
        conn.execute(SCHEMA_PG if using_postgres() else SCHEMA_SQLITE)
        conn.commit()
    finally:
        conn.close()


_DB_READY = False


def ensure_db_ready():
    global _DB_READY
    if _DB_READY:
        return
    init_db()
    _DB_READY = True


try:
    ensure_db_ready()
except Exception:  # noqa: BLE001
    app.logger.exception("Database init failed at startup; will retry on demand")


def _is_closed(conn):
    closed = getattr(conn, "closed", None)
    if closed is None:
        return False
    try:
        return bool(closed() if callable(closed) else closed)
    except Exception:  # noqa: BLE001
        return True


def get_db():
    ensure_db_ready()
    if "db" not in g or _is_closed(g.db):
        g.db = _connect()
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def _execute_write(db, sql, params=(), return_row=False):
    """쓰기 쿼리 실행. 연결이 요청 도중 끊겨 닫혔으면 한 번 다시 연결해 재시도한다."""
    try:
        cur = db.execute(sql, params)
        row = cur.fetchone() if return_row else None
        db.commit()
        return row if return_row else cur
    except Exception as exc:  # noqa: BLE001
        if using_postgres() and _is_pg_connection_error(exc) and _is_closed(db):
            fresh = _connect()
            g.db = fresh
            cur = fresh.execute(sql, params)
            row = cur.fetchone() if return_row else None
            fresh.commit()
            return row if return_row else cur
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise


def _is_pg_connection_error(exc):
    try:
        import psycopg

        return isinstance(exc, (psycopg.OperationalError, psycopg.InterfaceError))
    except Exception:  # noqa: BLE001
        return False


def now_kst_iso():
    return datetime.now(KST).isoformat(timespec="seconds")


def is_claude_mentioned(content):
    """메시지에 @클로드 또는 @claude(대소문자 무시)가 있으면 True."""
    lowered = (content or "").lower()
    return any(keyword in lowered for keyword in CLAUDE_MENTION_KEYWORDS)


def row_to_message(row):
    sender = row["sender"]
    return {
        "id": row["id"],
        "sender": sender,
        "sender_label": SENDER_LABELS.get(sender, sender),
        "content": row["content"],
        "created_at": row["created_at"],
    }


def add_message(sender, content):
    db = get_db()
    created_at = now_kst_iso()
    if using_postgres():
        row = _execute_write(
            db,
            "INSERT INTO messages (sender, content, created_at) VALUES (?, ?, ?) RETURNING id",
            (sender, content, created_at),
            return_row=True,
        )
        new_id = row["id"]
    else:
        cur = _execute_write(
            db,
            "INSERT INTO messages (sender, content, created_at) VALUES (?, ?, ?)",
            (sender, content, created_at),
        )
        new_id = cur.lastrowid
    return {
        "id": new_id,
        "sender": sender,
        "sender_label": SENDER_LABELS.get(sender, sender),
        "content": content,
        "created_at": created_at,
    }


# --------------------------------------------------------------------------
# ntfy 푸시 알림 (알크·뮤즈·제미나이·클로드 새 답글)
# --------------------------------------------------------------------------
def _ntfy_post(payload):
    try:
        resp = requests.post(
            NTFY_SERVER,
            json=payload,
            headers={"Content-Type": "application/json"},
            timeout=NTFY_TIMEOUT_SECONDS,
        )
        if resp.status_code >= 300:
            app.logger.warning(
                "ntfy notification failed: HTTP %s %s", resp.status_code, resp.text[:200]
            )
    except Exception:  # noqa: BLE001
        app.logger.exception("ntfy notification failed")


def notify_new_message(sender, content):
    """새 답글 알림을 ntfy로 보낸다.

    알림 전송 실패·지연이 채팅 API 응답을 막지 않도록 데몬 스레드에서 짧은
    타임아웃으로 보낸다. NTFY_TOPIC이 비어 있으면 아무것도 하지 않는다.
    """
    if not NTFY_TOPIC:
        return
    sender_label = SENDER_LABELS.get(sender, sender)
    message = " ".join(str(content or "").split())
    if len(message) > NTFY_MAX_MESSAGE_LEN:
        message = message[:NTFY_MAX_MESSAGE_LEN].rstrip() + "…"
    payload = {
        "topic": NTFY_TOPIC,
        "title": f"{sender_label} · AI 단톡방",
        "message": message,
        "click": NTFY_CLICK_URL,
    }
    threading.Thread(target=_ntfy_post, args=(payload,), daemon=True).start()


# --------------------------------------------------------------------------
# 인증
# --------------------------------------------------------------------------
def _extract_key():
    key = request.headers.get("X-Room-Key") or request.headers.get("X-API-Key")
    if key:
        return key.strip()
    auth = (request.headers.get("Authorization") or "").strip()
    if auth:
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return auth
    key = request.args.get("key")
    if key:
        return key.strip()
    cookie = request.cookies.get(COOKIE_NAME)
    if cookie:
        return cookie.strip()
    return ""


def is_authorized():
    if not ROOM_KEY:
        return False
    supplied = _extract_key()
    if not supplied:
        return False
    return hmac.compare_digest(supplied.encode("utf-8"), ROOM_KEY.encode("utf-8"))


def api_auth_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not ROOM_KEY:
            return jsonify({"ok": False, "error": "ROOM_KEY is not configured"}), 503
        if not is_authorized():
            return jsonify({"ok": False, "error": "unauthorized"}), 401
        return fn(*args, **kwargs)

    return wrapper


# --------------------------------------------------------------------------
# 화면
# --------------------------------------------------------------------------
@app.route("/")
def index():
    if not ROOM_KEY:
        return (
            render_template(
                "index.html",
                authorized=False,
                auth_error="서버에 방 키(ROOM_KEY)가 설정되어 있지 않습니다.",
            ),
            503,
        )
    supplied = request.args.get("key")
    if supplied is not None:
        supplied = supplied.strip()
        if supplied and hmac.compare_digest(
            supplied.encode("utf-8"), ROOM_KEY.encode("utf-8")
        ):
            resp = make_response(redirect("/"))
            resp.set_cookie(
                COOKIE_NAME,
                supplied,
                max_age=COOKIE_MAX_AGE,
                httponly=True,
                samesite="Lax",
                secure=request.is_secure,
            )
            return resp
        return (
            render_template(
                "index.html",
                authorized=False,
                auth_error="방 키가 올바르지 않습니다. 다시 입력해 주세요.",
            ),
            403,
        )
    if is_authorized():
        return render_template("index.html", authorized=True, auth_error="")
    return render_template("index.html", authorized=False, auth_error="")


@app.route("/favicon.ico")
def favicon():
    return ("", 204)


# --------------------------------------------------------------------------
# PWA (앱 설치: 매니페스트 · 서비스 워커 · 아이콘)
# 브라우저가 인증 없이도 읽어야 PWA로 인식하므로 방 키 인증을 걸지 않는다.
# --------------------------------------------------------------------------
@app.route("/manifest.json")
def manifest():
    resp = make_response(
        send_from_directory(
            app.static_folder,
            "manifest.json",
            mimetype="application/manifest+json",
            max_age=0,
        )
    )
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/sw.js")
def service_worker():
    resp = make_response(
        send_from_directory(
            app.static_folder,
            "sw.js",
            mimetype="application/javascript",
            max_age=0,
        )
    )
    # 루트(/) 전체를 제어하는 서비스 워커로 등록 허용
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


# --------------------------------------------------------------------------
# API
# --------------------------------------------------------------------------
@app.route("/healthz")
def healthz():
    return jsonify({"ok": True})


@app.route("/api/messages", methods=["GET"])
@api_auth_required
def api_messages():
    db = get_db()
    after_id = request.args.get("after_id", type=int)
    limit = request.args.get("limit", default=200, type=int)
    limit = max(1, min(limit, 500))
    if after_id is not None:
        rows = db.execute(
            "SELECT * FROM messages WHERE id > ? ORDER BY id ASC LIMIT ?",
            (after_id, limit),
        ).fetchall()
    else:
        rows = db.execute(
            "SELECT * FROM (SELECT * FROM messages ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
            (limit,),
        ).fetchall()
    messages = [row_to_message(r) for r in rows]
    return jsonify({"ok": True, "messages": messages, "count": len(messages)})


@app.route("/api/send", methods=["POST"])
@api_auth_required
def api_send():
    data = request.get_json(silent=True) or {}
    content = (data.get("content") or "").strip()
    if not content:
        return jsonify({"ok": False, "error": "content is required"}), 400
    if len(content) > MAX_CONTENT_LEN:
        return jsonify({"ok": False, "error": "content is too long"}), 400

    user_msg = add_message("user", content)

    gemini_msg = None
    gemini_error = None
    if GEMINI_API_KEY:
        try:
            reply_text = call_gemini()
            gemini_msg = add_message("gemini", reply_text)
            notify_new_message("gemini", reply_text)
        except Exception as exc:  # noqa: BLE001
            app.logger.exception("Gemini call failed")
            gemini_error = str(exc)[:300]
    else:
        gemini_error = "GEMINI_API_KEY is not configured"

    claude_msg = None
    claude_error = None
    # 비용 절약을 위해 @클로드/@claude 멘션이 있을 때만 클로드를 호출한다.
    # 멘션이 없으면 claude, claude_error 모두 None으로 두어 토스트도 뜨지 않는다.
    if is_claude_mentioned(content):
        if ANTHROPIC_API_KEY:
            try:
                reply_text = call_claude()
                claude_msg = add_message("claude", reply_text)
                notify_new_message("claude", reply_text)
            except Exception as exc:  # noqa: BLE001
                app.logger.exception("Claude call failed")
                claude_error = str(exc)[:300]
        else:
            claude_error = "ANTHROPIC_API_KEY is not configured"

    return jsonify(
        {
            "ok": True,
            "message": user_msg,
            "gemini": gemini_msg,
            "gemini_error": gemini_error,
            "claude": claude_msg,
            "claude_error": claude_error,
        }
    )


@app.route("/api/pending", methods=["GET"])
@api_auth_required
def api_pending():
    agent = (request.args.get("agent") or "").strip().lower()
    if agent not in VALID_AGENTS:
        return jsonify({"ok": False, "error": "agent must be 'muse' or 'lemon'"}), 400

    db = get_db()
    row = db.execute(
        "SELECT COALESCE(MAX(id), 0) AS last_id FROM messages WHERE sender = ?",
        (agent,),
    ).fetchone()
    last_reply_id = row["last_id"]

    after_id = request.args.get("after_id", type=int)
    base_id = max(last_reply_id, after_id) if after_id is not None else last_reply_id

    rows = db.execute(
        "SELECT * FROM messages WHERE id > ? AND sender != ? ORDER BY id ASC LIMIT 200",
        (base_id, agent),
    ).fetchall()
    pending = [row_to_message(r) for r in rows]
    latest_id = db.execute("SELECT COALESCE(MAX(id), 0) AS m FROM messages").fetchone()["m"]
    return jsonify(
        {
            "ok": True,
            "agent": agent,
            "last_reply_id": last_reply_id,
            "latest_id": latest_id,
            "has_pending": len(pending) > 0,
            "pending": pending,
            "count": len(pending),
        }
    )


@app.route("/api/reply", methods=["POST"])
@api_auth_required
def api_reply():
    data = request.get_json(silent=True) or {}
    agent = (data.get("agent") or "").strip().lower()
    content = (data.get("content") or "").strip()
    if agent not in VALID_AGENTS:
        return jsonify({"ok": False, "error": "agent must be 'muse' or 'lemon'"}), 400
    if not content:
        return jsonify({"ok": False, "error": "content is required"}), 400
    if len(content) > MAX_CONTENT_LEN:
        return jsonify({"ok": False, "error": "content is too long"}), 400
    msg = add_message(agent, content)
    notify_new_message(agent, content)
    return jsonify({"ok": True, "message": msg})


@app.route("/api/clear", methods=["POST"])
@api_auth_required
def api_clear():
    """오래된 대화 정리/전체 삭제.

    - {"mode": "all"}                       → 모든 메시지 삭제
    - {"mode": "keep_last", "count": 50}   → 최신 count개(기본 50)만 남기고 오래된 메시지 삭제
    응답: {"ok": true, "mode": ..., "deleted": 삭제 건수, "remaining": 남은 건수}
    """
    data = request.get_json(silent=True) or {}
    mode = (data.get("mode") or "").strip().lower()
    if mode not in ("all", "keep_last"):
        return jsonify({"ok": False, "error": "mode must be 'all' or 'keep_last'"}), 400

    count = None
    if mode == "keep_last":
        raw = data.get("count", 50)
        if raw is None:
            raw = 50
        if isinstance(raw, bool):
            return jsonify({"ok": False, "error": "count must be an integer"}), 400
        try:
            count = int(raw)
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "count must be an integer"}), 400
        if count < 0:
            return jsonify({"ok": False, "error": "count must be 0 or greater"}), 400

    db = get_db()
    if mode == "all" or count == 0:
        cur = _execute_write(db, "DELETE FROM messages")
    else:
        cur = _execute_write(
            db,
            "DELETE FROM messages WHERE id NOT IN "
            "(SELECT id FROM messages ORDER BY id DESC LIMIT ?)",
            (count,),
        )
    deleted = max(cur.rowcount or 0, 0)
    remaining = db.execute("SELECT COUNT(*) AS c FROM messages").fetchone()["c"]
    return jsonify(
        {
            "ok": True,
            "mode": mode,
            "deleted": int(deleted),
            "remaining": int(remaining),
        }
    )


# --------------------------------------------------------------------------
# Gemini
# --------------------------------------------------------------------------
def build_gemini_contents(history_limit=40):
    db = get_db()
    rows = db.execute(
        "SELECT * FROM (SELECT * FROM messages ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
        (history_limit,),
    ).fetchall()
    contents = []
    for r in rows:
        if r["sender"] == "gemini":
            role = "model"
            text = r["content"]
        else:
            role = "user"
            label = SENDER_LABELS.get(r["sender"], r["sender"])
            text = f"[{label}] {r['content']}"
        if contents and contents[-1]["role"] == role:
            contents[-1]["parts"][0]["text"] += "\n" + text
        else:
            contents.append({"role": role, "parts": [{"text": text}]})
    if not contents or contents[0]["role"] != "user":
        contents.insert(0, {"role": "user", "parts": [{"text": "(AI 단톡방 대화 시작)"}]})
    return contents


def _gemini_post(contents):
    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": contents,
        "generationConfig": {
            "temperature": 0.9,
            "maxOutputTokens": 1024,
            "thinkingConfig": {"thinkingLevel": "minimal"},
        },
    }
    return requests.post(
        GEMINI_URL,
        headers={
            "x-goog-api-key": GEMINI_API_KEY,
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=30,
    )


def call_gemini():
    contents = build_gemini_contents()
    resp = _gemini_post(contents)
    if resp.status_code == 503:
        time.sleep(0.4)
        resp = _gemini_post(contents)
    if resp.status_code != 200:
        detail = ""
        try:
            detail = resp.json().get("error", {}).get("message", "")
        except Exception:  # noqa: BLE001
            detail = resp.text[:200]
        raise RuntimeError(f"Gemini API error {resp.status_code}: {detail[:300]}")

    data = resp.json()
    candidates = data.get("candidates") or []
    parts_text = []
    if candidates:
        for part in candidates[0].get("content", {}).get("parts") or []:
            if isinstance(part, dict) and part.get("text"):
                parts_text.append(part["text"])
    text = "".join(parts_text).strip()
    if not text:
        block = (data.get("promptFeedback") or {}).get("blockReason")
        raise RuntimeError(
            "Gemini returned no text" + (f" (blockReason={block})" if block else "")
        )
    return text


# --------------------------------------------------------------------------
# Claude (Anthropic)
# --------------------------------------------------------------------------
def build_claude_messages(history_limit=40):
    """최근 대화를 Anthropic Messages API 형식(role: user/assistant)으로 만든다."""
    db = get_db()
    rows = db.execute(
        "SELECT * FROM (SELECT * FROM messages ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
        (history_limit,),
    ).fetchall()
    messages = []
    for r in rows:
        if r["sender"] == "claude":
            role = "assistant"
            text = r["content"]
        else:
            role = "user"
            label = SENDER_LABELS.get(r["sender"], r["sender"])
            text = f"[{label}] {r['content']}"
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"] += "\n" + text
        else:
            messages.append({"role": role, "content": text})
    if not messages or messages[0]["role"] != "user":
        messages.insert(0, {"role": "user", "content": "(AI 단톡방 대화 시작)"})
    return messages


def _claude_post(messages):
    payload = {
        "model": CLAUDE_MODEL,
        "max_tokens": 2048,
        "system": CLAUDE_SYSTEM_PROMPT,
        "messages": messages,
    }
    return requests.post(
        CLAUDE_URL,
        headers={
            "x-api-key": ANTHROPIC_API_KEY,
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        },
        json=payload,
        timeout=CLAUDE_TIMEOUT_SECONDS,
    )


def call_claude():
    messages = build_claude_messages()
    resp = _claude_post(messages)
    if resp.status_code == 529:
        time.sleep(0.4)
        resp = _claude_post(messages)
    if resp.status_code != 200:
        detail = ""
        try:
            detail = resp.json().get("error", {}).get("message", "")
        except Exception:  # noqa: BLE001
            detail = resp.text[:200]
        raise RuntimeError(f"Claude API error {resp.status_code}: {detail[:300]}")

    data = resp.json()
    parts_text = []
    for block in data.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
            parts_text.append(block["text"])
    text = "".join(parts_text).strip()
    if not text:
        raise RuntimeError("Claude returned no text")
    return text


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False)
