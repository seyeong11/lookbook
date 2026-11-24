"""SQLite 저장소 (사용자 + 보관함).

users : 회원 (비밀번호는 해시로만 저장)
looks : 저장한 코디 한 건 = 입력값 + Gemini 결과(JSON 문자열), user_id 로 주인 구분
ai_logs: AI 호출 기록 (성공/비상모드, 모델, 걸린 시간, 오류) -> 제출용 검증 기록 자료
"""
import os
import sqlite3
from datetime import datetime

DB_PATH = os.environ.get("DATABASE_PATH", os.path.join(os.path.dirname(__file__), "instance", "lookbook.db"))


def get_conn():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def init_db():
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                created_at    TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS looks (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id     INTEGER,
                weather     TEXT NOT NULL,
                purpose     TEXT NOT NULL,
                mood        TEXT NOT NULL DEFAULT '',
                main_item   TEXT NOT NULL,
                basics      TEXT NOT NULL DEFAULT '',
                result_json TEXT NOT NULL,
                created_at  TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ai_logs (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id    INTEGER,
                status     TEXT NOT NULL,          -- ok: AI 성공, fallback: AI 실패로 예시 코디 표시
                model      TEXT NOT NULL DEFAULT '',
                ms         INTEGER NOT NULL DEFAULT 0,
                error      TEXT NOT NULL DEFAULT '',
                weather    TEXT NOT NULL DEFAULT '',
                purpose    TEXT NOT NULL DEFAULT '',
                mood       TEXT NOT NULL DEFAULT '',
                main_item  TEXT NOT NULL DEFAULT '',
                summary    TEXT NOT NULL DEFAULT '',
                rating     INTEGER NOT NULL DEFAULT 0,   -- 1: 좋아요, -1: 별로예요, 0: 평가 안 함
                reason     TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        # 예전 버전으로 만든 DB 파일이 있어도 동작하도록 부족한 컬럼을 보정
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(looks)")]
        if "mood" not in cols:
            conn.execute("ALTER TABLE looks ADD COLUMN mood TEXT NOT NULL DEFAULT ''")
        if "user_id" not in cols:
            conn.execute("ALTER TABLE looks ADD COLUMN user_id INTEGER")
        log_cols = [r["name"] for r in conn.execute("PRAGMA table_info(ai_logs)")]
        if "rating" not in log_cols:
            conn.execute("ALTER TABLE ai_logs ADD COLUMN rating INTEGER NOT NULL DEFAULT 0")
        if "reason" not in log_cols:
            conn.execute("ALTER TABLE ai_logs ADD COLUMN reason TEXT NOT NULL DEFAULT ''")


# ───────── 사용자 ─────────
def create_user(username, password_hash):
    """새 사용자 id 반환. 아이디가 이미 있으면 None."""
    try:
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO users (username, password_hash, created_at) VALUES (?, ?, ?)",
                (username, password_hash, _now()),
            )
            return cur.lastrowid
    except sqlite3.IntegrityError:
        return None


def get_user(user_id):
    with get_conn() as conn:
        return conn.execute("SELECT id, username, created_at FROM users WHERE id = ?", (user_id,)).fetchone()


def get_user_by_username(username):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()


# ───────── 보관함 (항상 user_id 로 주인 확인) ─────────
def add_look(user_id, weather, purpose, mood, main_item, basics, result_json):
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO looks (user_id, weather, purpose, mood, main_item, basics, result_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, weather, purpose, mood, main_item, basics, result_json, _now()),
        )
        return cur.lastrowid


def list_looks(user_id):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM looks WHERE user_id = ? ORDER BY id DESC", (user_id,)).fetchall()


def count_looks(user_id):
    with get_conn() as conn:
        return conn.execute("SELECT COUNT(*) FROM looks WHERE user_id = ?", (user_id,)).fetchone()[0]


def get_look(look_id, user_id):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM looks WHERE id = ? AND user_id = ?", (look_id, user_id)).fetchone()


def delete_look(look_id, user_id):
    with get_conn() as conn:
        conn.execute("DELETE FROM looks WHERE id = ? AND user_id = ?", (look_id, user_id))


# ───────── AI 호출 기록 ─────────
def add_ai_log(user_id, status, model, ms, error, weather, purpose, mood, main_item, summary):
    """기록을 저장하고 새 기록의 id 를 반환한다."""
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO ai_logs (user_id, status, model, ms, error, weather, purpose, mood, main_item, summary, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, status, model, int(ms), error[:300], weather, purpose, mood, main_item, summary[:200], _now()),
        )
        return cur.lastrowid


def set_rating(log_id, rating, reason):
    """AI가 정상 응답한(status='ok') 기록에만 평가를 남긴다. 반영됐으면 True."""
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE ai_logs SET rating = ?, reason = ? WHERE id = ? AND status = 'ok'",
            (rating, reason[:60], log_id),
        )
        return cur.rowcount == 1


def list_ai_logs(limit=200):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM ai_logs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


def ai_log_stats():
    """전체 통계: 호출 수, 성공/비상 수, 성공 호출의 평균 시간, 모델별 성공 수와 평균 시간."""
    with get_conn() as conn:
        total, ok, fb, avg_ms = conn.execute(
            "SELECT COUNT(*), "
            "COALESCE(SUM(status='ok'), 0), COALESCE(SUM(status='fallback'), 0), "
            "COALESCE(AVG(CASE WHEN status='ok' THEN ms END), 0) FROM ai_logs"
        ).fetchone()
        models = conn.execute(
            "SELECT model, COUNT(*) AS n, CAST(AVG(ms) AS INTEGER) AS avg_ms, "
            "COALESCE(SUM(rating = 1), 0) AS up, COALESCE(SUM(rating = -1), 0) AS down FROM ai_logs "
            "WHERE status='ok' GROUP BY model ORDER BY n DESC"
        ).fetchall()
        up, down = conn.execute(
            "SELECT COALESCE(SUM(rating = 1), 0), COALESCE(SUM(rating = -1), 0) FROM ai_logs WHERE status = 'ok'"
        ).fetchone()
        reasons = conn.execute(
            "SELECT reason, COUNT(*) AS n FROM ai_logs WHERE rating = -1 AND reason != '' "
            "GROUP BY reason ORDER BY n DESC"
        ).fetchall()
    rated = up + down
    return {
        "total": total, "ok": ok, "fallback": fb, "avg_ms": int(avg_ms),
        "up": up, "down": down, "rated": rated,
        "satisfaction": round(up * 100 / rated, 1) if rated else None,
        "models": [dict(m) for m in models], "reasons": [dict(r) for r in reasons],
    }
