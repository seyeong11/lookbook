"""SQLite 저장소 (사용자 + 보관함).

users : 회원 (비밀번호는 해시로만 저장)
looks : 저장한 코디 한 건 = 입력값 + Gemini 결과(JSON 문자열), user_id 로 주인 구분
ai_logs: AI 호출 기록 (성공/비상모드, 모델, 걸린 시간, 오류) -> 제출용 검증 기록 자료
settings: 관리자 설정 (AI 켜기/끄기 등)
products / product_keywords: 상품 카탈로그. AI 추천 아이템 이름을 SQL 로 상품에 매핑 (catalog.py)
"""
import os
import sqlite3
from datetime import datetime, timedelta, timezone

DB_PATH = os.environ.get("DATABASE_PATH", os.path.join(os.path.dirname(__file__), "instance", "lookbook.db"))


def get_conn():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


# 서버(Render)는 UTC 로 돌기 때문에 한국 시간으로 고정해서 기록합니다.
KST = timezone(timedelta(hours=9), "KST")


def _now():
    return datetime.now(KST).strftime("%Y-%m-%d %H:%M")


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
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS products (
                id       INTEGER PRIMARY KEY AUTOINCREMENT,
                code     TEXT NOT NULL UNIQUE,
                category TEXT NOT NULL,              -- top / bottom / shoes
                name     TEXT NOT NULL,
                color    TEXT NOT NULL DEFAULT '#dddddd',
                image    TEXT NOT NULL DEFAULT ''    -- static/img/products/ 안의 파일명 또는 http(s) URL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS product_keywords (
                product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
                keyword    TEXT NOT NULL,
                weight     INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (product_id, keyword)
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_products_category ON products(category)")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS shop_cache (
                query        TEXT PRIMARY KEY,       -- 무신사 검색어
                product_json TEXT NOT NULL,          -- 상품 정보 JSON ('null' = 검색 결과 없음)
                fetched_at   TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key   TEXT PRIMARY KEY,                -- 관리자 설정 (예: ai_enabled = '1' / '0')
                value TEXT NOT NULL
            )
            """
        )
        _seed_products(conn)
        # 예전 버전으로 만든 DB 파일이 있어도 동작하도록 부족한 컬럼을 보정
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(looks)")]
        if "mood" not in cols:
            conn.execute("ALTER TABLE looks ADD COLUMN mood TEXT NOT NULL DEFAULT ''")
        if "user_id" not in cols:
            conn.execute("ALTER TABLE looks ADD COLUMN user_id INTEGER")
        if "share_token" not in cols:  # 공유 링크용 무작위 토큰 (NULL = 공유 안 함)
            conn.execute("ALTER TABLE looks ADD COLUMN share_token TEXT")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_looks_share ON looks(share_token) WHERE share_token IS NOT NULL")
        log_cols = [r["name"] for r in conn.execute("PRAGMA table_info(ai_logs)")]
        if "rating" not in log_cols:
            conn.execute("ALTER TABLE ai_logs ADD COLUMN rating INTEGER NOT NULL DEFAULT 0")
        if "reason" not in log_cols:
            conn.execute("ALTER TABLE ai_logs ADD COLUMN reason TEXT NOT NULL DEFAULT ''")


def _seed_products(conn):
    """catalog.PRODUCTS 를 DB 에 반영. 이미 있는 상품은 이름/색/키워드만 갱신하고 image 값은 건드리지 않는다."""
    from catalog import PRODUCTS

    for code, category, name, color, keywords in PRODUCTS:
        conn.execute(
            "INSERT INTO products (code, category, name, color, image) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(code) DO UPDATE SET category = excluded.category, name = excluded.name, color = excluded.color",
            (code, category, name, color, f"{code}.jpg"),
        )
        pid = conn.execute("SELECT id FROM products WHERE code = ?", (code,)).fetchone()[0]
        conn.execute("DELETE FROM product_keywords WHERE product_id = ?", (pid,))
        conn.executemany(
            "INSERT INTO product_keywords (product_id, keyword, weight) VALUES (?, ?, ?)",
            [(pid, kw.replace(" ", ""), w) for kw, w in keywords.items()],
        )


# ───────── 상품 매핑 ─────────
def match_product(category, item_name):
    """AI 가 추천한 아이템 이름에 들어 있는 키워드 가중치를 합산해 같은 칸에서 가장 비슷한 상품 1개를 반환.
    띄어쓰기는 무시하고 비교한다 (예: "데님 자켓" == "데님자켓"). 맞는 키워드가 하나도 없으면 None."""
    with get_conn() as conn:
        return conn.execute(
            """
            SELECT p.*, SUM(k.weight) AS score
            FROM products p
            JOIN product_keywords k ON k.product_id = p.id
            WHERE p.category = ?
              AND instr(replace(?, ' ', ''), k.keyword) > 0
            GROUP BY p.id
            ORDER BY score DESC, p.id
            LIMIT 1
            """,
            (category, item_name or ""),
        ).fetchone()


# ───────── 무신사 상품 캐시 ─────────
SHOP_CACHE_DAYS = 3       # 찾은 상품은 3일 동안 다시 쓰고 (가격·품절이 바뀔 수 있어서)
SHOP_MISS_HOURS = 6       # 검색 결과가 없던 검색어는 6시간 뒤 다시 찾아봄


def get_shop_cache(query):
    """(캐시 있음 여부, 상품 dict 또는 None)"""
    import json
    with get_conn() as conn:
        row = conn.execute(
            "SELECT product_json FROM shop_cache WHERE query = ? AND fetched_at > "
            "CASE WHEN product_json = 'null' THEN datetime('now', ?) ELSE datetime('now', ?) END",
            (query, f"-{SHOP_MISS_HOURS} hours", f"-{SHOP_CACHE_DAYS} days"),
        ).fetchone()
    if row is None:
        return False, None
    return True, json.loads(row["product_json"])


def set_shop_cache(query, product):
    import json
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO shop_cache (query, product_json, fetched_at) VALUES (?, ?, datetime('now')) "
            "ON CONFLICT(query) DO UPDATE SET product_json = excluded.product_json, fetched_at = excluded.fetched_at",
            (query, json.dumps(product, ensure_ascii=False)),
        )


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


def set_password(user_id, password_hash):
    with get_conn() as conn:
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (password_hash, user_id))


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


def set_share_token(look_id, user_id, token):
    """내 코디의 공유 토큰을 설정(token=None 이면 공유 끄기). 내 코디가 맞아 반영됐으면 True."""
    with get_conn() as conn:
        return conn.execute(
            "UPDATE looks SET share_token = ? WHERE id = ? AND user_id = ?", (token, look_id, user_id)
        ).rowcount == 1


def get_shared_look(token):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM looks WHERE share_token = ?", (token,)).fetchone()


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


# ───────── 관리자: 설정 ─────────
def get_setting(key, default=""):
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key, value):
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )


def shop_cache_count():
    with get_conn() as conn:
        return conn.execute("SELECT COUNT(*) FROM shop_cache").fetchone()[0]


def clear_shop_cache():
    """무신사 상품 캐시를 모두 지우고 지운 개수를 반환한다."""
    with get_conn() as conn:
        return conn.execute("DELETE FROM shop_cache").rowcount


# ───────── 관리자: 대시보드 ─────────
def admin_overview(days=7):
    """서비스 현황: 회원·저장·추천 수, 최근 며칠 일별 추천 수, 인기 무드/목적/메인 아이템."""
    today = datetime.now(KST).date()
    day_keys = [(today - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(days - 1, -1, -1)]
    with get_conn() as conn:
        users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        looks = conn.execute("SELECT COUNT(*) FROM looks").fetchone()[0]
        total, ok = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(status = 'ok'), 0) FROM ai_logs"
        ).fetchone()
        today_n = conn.execute(
            "SELECT COUNT(*) FROM ai_logs WHERE substr(created_at, 1, 10) = ?", (day_keys[-1],)
        ).fetchone()[0]
        rows = conn.execute(
            "SELECT substr(created_at, 1, 10) AS d, COUNT(*) AS n, COALESCE(SUM(status = 'ok'), 0) AS ok "
            "FROM ai_logs WHERE substr(created_at, 1, 10) >= ? GROUP BY d",
            (day_keys[0],),
        ).fetchall()

        def top(column, limit):
            return [dict(r) for r in conn.execute(
                f"SELECT {column} AS name, COUNT(*) AS n FROM ai_logs WHERE {column} != '' "
                f"GROUP BY {column} ORDER BY n DESC, name LIMIT ?", (limit,)
            )]

        moods, purposes, items = top("mood", 3), top("purpose", 3), top("main_item", 5)
    by_day = {r["d"]: r for r in rows}
    daily = [{"day": d[5:].replace("-", "/"), "n": by_day[d]["n"] if d in by_day else 0,
              "ok": by_day[d]["ok"] if d in by_day else 0} for d in day_keys]
    peak = max([x["n"] for x in daily] + [1])
    for x in daily:
        x["pct"] = round(x["n"] * 100 / peak)
    return {
        "users": users, "looks": looks, "total": total, "ok": ok, "today": today_n,
        "ok_rate": round(ok * 100 / total, 1) if total else None,
        "daily": daily, "moods": moods, "purposes": purposes, "top_items": items,
    }


# ───────── 관리자: 회원 관리 ─────────
def list_users_admin():
    """회원 목록: 가입일, 저장한 코디 수, 받은 추천 수, 마지막 추천 시각."""
    with get_conn() as conn:
        return conn.execute(
            "SELECT u.id, u.username, u.created_at, "
            "(SELECT COUNT(*) FROM looks l WHERE l.user_id = u.id) AS looks, "
            "(SELECT COUNT(*) FROM ai_logs a WHERE a.user_id = u.id) AS calls, "
            "(SELECT MAX(created_at) FROM ai_logs a WHERE a.user_id = u.id) AS last_call "
            "FROM users u ORDER BY u.id DESC"
        ).fetchall()


def delete_user(user_id):
    """회원과 그 회원의 저장 코디를 지운다. AI 호출 기록은 검증 자료라 남기고 회원 연결만 끊는다.
    지웠으면 True."""
    with get_conn() as conn:
        conn.execute("DELETE FROM looks WHERE user_id = ?", (user_id,))
        conn.execute("UPDATE ai_logs SET user_id = NULL WHERE user_id = ?", (user_id,))
        return conn.execute("DELETE FROM users WHERE id = ?", (user_id,)).rowcount == 1
