import csv
import io
import json
import os
import re
import secrets
import sys
import threading
from functools import wraps
from urllib.parse import quote

for _stream in (sys.stdout, sys.stderr):  # 콘솔 인코딩이 한글을 못 써도 print 때문에 서버가 죽지 않게
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

if os.name == "nt":  # 윈도우: OS 인증서 저장소 사용 (학교망/백신 인증서 문제 해결)
    try:
        import truststore
        truststore.inject_into_ssl()
    except ImportError:
        pass

from dotenv import load_dotenv
from flask import Flask, Response, abort, flash, g, jsonify, redirect, render_template, request, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

load_dotenv()  # .env 의 GEMINI_API_KEY 등을 환경변수로 읽기 (반드시 ai/db import 전에)

import ai  # noqa: E402
import db  # noqa: E402
import limits  # noqa: E402
import shop  # noqa: E402

# 배포 환경 여부: Render 는 RENDER 환경변수를 자동으로 넣어 줍니다. 다른 곳에 배포하면 APP_ENV=production 을 직접 넣으세요.
IS_PROD = bool(os.environ.get("RENDER")) or os.environ.get("APP_ENV") == "production"

_secret = os.environ.get("SECRET_KEY", "")
if IS_PROD and (len(_secret) < 16 or _secret == "dev-only-change-me" or "아무_긴_문자열" in _secret):
    # 키가 없거나 예시 값 그대로면 남이 로그인 세션을 위조할 수 있으므로 서버를 아예 시작하지 않음
    raise RuntimeError("배포 환경에서는 SECRET_KEY 환경변수를 16자 이상의 임의 문자열로 설정해야 합니다.")

app = Flask(__name__)
app.secret_key = _secret or "dev-only-change-me"
app.config["MAX_CONTENT_LENGTH"] = 1 * 1024 * 1024  # 요청 크기 1MB 제한
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = IS_PROD  # 배포(HTTPS)에서는 쿠키를 HTTPS 로만 전송
if os.environ.get("RENDER"):
    # Render 는 프록시 뒤에서 돌아가므로 X-Forwarded-For 의 실제 접속자 IP 를 써야 IP별 제한이 제대로 동작
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

# (값, 아이콘) 형태. 값은 서버에서 검증할 때 그대로 비교합니다.
WEATHERS = [("맑음", "☀️"), ("흐림", "☁️"), ("비", "🌧️"), ("눈·한파", "❄️")]
TEMPS = ["쌀쌀함 (10~15°C)", "서늘함 (16~19°C)", "따뜻함 (20~25°C)", "무더움 (26°C+)", "영하·혹한 (<0°C)"]
PURPOSES = [
    ("캠퍼스 일상", "🏫"), ("데이트·소개팅", "🌷"), ("발표·단정하게", "💼"),
    ("카페·전시 외출", "☕"), ("운동·액티비티", "🏃"),
]
MOODS = [
    ("스트릿 & 고프코어", "⚡"), ("미니멀 & 클린", "◻️"),
    ("시티보이 & 아메카지", "🧢"), ("댄디 & 비즈니스 캐주얼", "👞"),
]
MOOD_IMAGES = {
    "스트릿 & 고프코어": "mood-street.jpg", "미니멀 & 클린": "mood-minimal.jpg",
    "시티보이 & 아메카지": "mood-cityboy.jpg", "댄디 & 비즈니스 캐주얼": "mood-dandy.jpg",
}
# 결과 카드(매거진형) 머리 제목: 무드별 고정 문구. 앞부분은 진하게, 뒷부분은 회색 기울임으로 표시
MOOD_TITLES = {
    "스트릿 & 고프코어": {"label": "STREET", "lead": "크게 입고,", "tail": "편하게"},
    "미니멀 & 클린": {"label": "MINIMAL", "lead": "기본만으로,", "tail": "깔끔하게"},
    "시티보이 & 아메카지": {"label": "CITY BOY", "lead": "여유 있게,", "tail": "도시적으로"},
    "댄디 & 비즈니스 캐주얼": {"label": "DANDY", "lead": "단정하게,", "tail": "딱딱하지 않게"},
}
BASICS = [
    "흰 티셔츠", "검정 티셔츠", "셔츠", "맨투맨", "후드티", "가디건",
    "진청 청바지", "연청 청바지", "검정 슬랙스", "베이지·카키 면바지", "트레이닝 바지",
    "흰 운동화", "검정 운동화", "로퍼", "청자켓", "바람막이", "코트",
]
# 메인 아이템 입력칸 아래의 추천 키워드 (눌러서 입력칸 채우기)
SUGGESTIONS = ["연청 와이드 데님", "블랙 플리츠 스커트", "스웨이드 워크자켓", "크림 코듀로이 팬츠"]
MAX_ITEM_LEN = 40
FITS = ["여유 있게", "정사이즈", "슬림하게"]  # 선호 핏 (비워 두면 '상관없음')
HEIGHT_MIN, HEIGHT_MAX = 130, 210  # 키(cm) 입력 범위. 저장하지 않고 추천 요청에만 사용
# 👎 를 눌렀을 때 고르는 이유 (프롬프트를 어디서 고칠지 알려주는 근거)
REASONS = ["옷 조합이 어색해요", "설명이 어려워요", "대체 아이템이 이상해요", "날씨·목적에 안 맞아요", "기타"]
MAX_RATABLE = 30  # 한 세션에서 평가할 수 있는 최근 추천 개수

# AI 호출 기록 화면(/admin/logs)을 볼 수 있는 관리자 아이디. .env 에 ADMIN_USERNAME=내아이디 로 지정 (없으면 아무도 못 봄)
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "").strip()

def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


# 요청 횟수 제한 (환경변수로 조절 가능). 학교처럼 여러 명이 같은 IP 를 쓰는 곳을 고려해 넉넉하게 잡음.
RATE_PER_MIN = _env_int("RATE_PER_MIN", 10)            # 한 IP 가 1분에 받을 수 있는 추천 수
RATE_PER_DAY = _env_int("RATE_PER_DAY", 150)           # 한 IP 가 하루에 받을 수 있는 추천 수
GLOBAL_DAILY_CAP = _env_int("GLOBAL_DAILY_CAP", 1000)  # 서버 전체 하루 AI 호출 상한 (Gemini 무료 한도 보호)
REGISTER_PER_HOUR = _env_int("REGISTER_PER_HOUR", 10)  # 한 IP 가 1시간에 만들 수 있는 계정 수
LOGIN_MAX_FAILS = 5                                    # 같은 아이디로 연속 실패 허용 횟수
LOGIN_IP_MAX_FAILS = 30                                # 한 IP 의 로그인 실패 허용 횟수
LOGIN_WINDOW = 15 * 60                                 # 실패를 세는 시간(초) = 잠금 시간

limiter = limits.Limiter()
ai_daily = limits.DailyCounter()


def client_ip():
    return request.remote_addr or "unknown"


USERNAME_RE = re.compile(r"^[A-Za-z0-9_가-힣]{3,20}$")
MIN_PASSWORD_LEN = 8
MAX_PASSWORD_LEN = 100
DUMMY_HASH = generate_password_hash("dummy-password-for-timing")  # 없는 아이디도 같은 시간이 걸리게

db.init_db()


# ───────── 공통: 현재 사용자, CSRF, 템플릿 변수 ─────────
@app.before_request
def load_user():
    g.user = None
    user_id = session.get("user_id")
    if user_id:
        g.user = db.get_user(user_id)
        if g.user is None:  # 삭제됐거나 잘못된 세션
            session.pop("user_id", None)


@app.before_request
def csrf_protect():
    """모든 POST 요청은 폼에 들어 있는 토큰이 세션의 토큰과 같아야 통과."""
    if request.method == "POST":
        sent = request.form.get("csrf_token", "")
        expected = session.get("csrf_token", "")
        if not expected or not secrets.compare_digest(sent.encode(), expected.encode()):
            abort(400)


def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(16)
    return session["csrf_token"]


app.jinja_env.globals["csrf_token"] = csrf_token
app.jinja_env.globals["mood_titles"] = MOOD_TITLES


@app.context_processor
def inject_globals():
    return {
        "current_user": g.user,
        "is_admin": is_admin(),
        "saved_count": db.count_looks(g.user["id"]) if g.user else 0,
    }


@app.template_filter("urlq")
def urlq(value):
    return quote(value or "")


def is_admin():
    return bool(g.user and ADMIN_USERNAME and g.user["username"].lower() == ADMIN_USERNAME.lower())


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            flash("로그인이 필요해요.")
            return redirect(url_for("login"))
        if not is_admin():
            abort(404)  # 관리자 화면이 있다는 사실도 숨김
        return view(*args, **kwargs)
    return wrapped


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            flash("로그인이 필요해요.")
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


# ───────── 입력 검증 (코디 폼) ─────────
def _names(pairs):
    return [p[0] for p in pairs]


def _weather_text(weather, temp):
    return f"{weather} · {temp}"


def _default_form(mood=None):
    return {
        "weather": WEATHERS[0][0], "temp": TEMPS[0], "purpose": PURPOSES[0][0],
        "mood": mood if mood in _names(MOODS) else MOODS[0][0], "main_item": "", "basics": [], "height": "", "fit": "",
    }


def _form_from_request(src):
    return {
        "weather": src.get("weather", ""), "temp": src.get("temp", ""),
        "purpose": src.get("purpose", ""), "mood": src.get("mood", ""),
        "main_item": (src.get("main_item") or "").strip(),
        "height": (src.get("height") or "").strip(), "fit": src.get("fit", ""),
        "basics": [b for b in src.getlist("basics") if b in BASICS],
    }


def _validate(form):
    """폼 입력 검증. 오류 메시지를 반환(문제 없으면 None)."""
    if form["weather"] not in _names(WEATHERS):
        return "날씨를 선택해 주세요."
    if form["temp"] not in TEMPS:
        return "체감 기온을 선택해 주세요."
    if form["purpose"] not in _names(PURPOSES):
        return "외출 목적을 선택해 주세요."
    if form["mood"] not in _names(MOODS):
        return "선호 스타일 무드를 선택해 주세요."
    if not form["main_item"]:
        return "꼭 입고 싶은 메인 아이템을 적어 주세요. (예: 오버사이즈 회색 후드티)"
    if len(form["main_item"]) > MAX_ITEM_LEN:
        return f"아이템 설명은 {MAX_ITEM_LEN}자 이내로 적어 주세요."
    if form["height"] and not (form["height"].isdigit() and HEIGHT_MIN <= int(form["height"]) <= HEIGHT_MAX):
        return f"키는 {HEIGHT_MIN}~{HEIGHT_MAX} 사이의 숫자(cm)로 적어 주세요. 비워 두셔도 돼요."
    if form["fit"] and form["fit"] not in FITS:
        return "선호 핏을 다시 선택해 주세요."
    return None


PRODUCT_IMG_DIR = os.path.join(app.static_folder, "img", "products")


def _products_for(result):
    """추천 결과의 상의/하의/신발마다 보여줄 상품. {칸: dict}
    1순위: 무신사 실제 상품 (AI 검색어로 검색) / 2순위: 카탈로그 매핑(대표색 일러스트) / 둘 다 없으면 칸이 빠짐."""
    out = {}
    if not result:
        return out
    outfit = result.get("outfit", {})
    queries = result.get("search_queries", {})
    try:
        real = shop.find_products({s: queries.get(s) or (outfit.get(s) or {}).get("name", "") for s in ("top", "bottom", "shoes")})
    except Exception as e:  # noqa: BLE001  상품을 못 가져와도 추천 화면은 그대로 보여준다
        print(f"[실제 상품 가져오기 실패] {type(e).__name__}: {e}")
        real = {}
    for slot in ("top", "bottom", "shoes"):
        if slot in real:
            out[slot] = real[slot]
            continue
        prod = _catalog_product(slot, (outfit.get(slot) or {}).get("name", ""))
        if prod:
            out[slot] = prod
    return out


def _catalog_product(slot, name):
    """카탈로그에서 이름이 가장 비슷한 상품 (대표색 일러스트 또는 사진). 없으면 None."""
    try:
        row = db.match_product(slot, name)
    except Exception as e:  # noqa: BLE001
        print(f"[상품 매핑 실패] {type(e).__name__}: {e}")
        row = None
    if row is None:
        return None
    image = row["image"] or ""
    if image.startswith(("http://", "https://")):
        photo = image
    elif image and os.path.isfile(os.path.join(PRODUCT_IMG_DIR, image)):
        photo = url_for("static", filename=f"img/products/{image}")
    else:
        photo = ""
    return {"name": row["name"], "color": row["color"], "image": photo}


def _render_index(form, result=None, look=None, result_json="", status=200, fallback_used=False, log_id=None):
    return render_template(
        "index.html",
        weathers=WEATHERS, temps=TEMPS, purposes=PURPOSES, moods=MOODS, mood_images=MOOD_IMAGES, basics=BASICS, fits=FITS,
        suggestions=SUGGESTIONS, form=form, result=result, look=look, result_json=result_json,
        fallback_used=fallback_used, log_id=log_id, reasons=REASONS, products=_products_for(result),
    ), status


def _log_ai(form, weather_text, status, meta, result):
    """AI 호출 기록 저장. 기록 실패가 사용자 화면을 망치지 않게 예외는 삼킨다."""
    try:
        return db.add_ai_log(
            g.user["id"] if g.user else None, status, meta.get("model", ""), meta.get("ms", 0),
            meta.get("error", ""), weather_text, form["purpose"], form["mood"], form["main_item"],
            result.get("summary", ""),
        )
    except Exception as e:  # noqa: BLE001
        print(f"[AI 기록 저장 실패] {type(e).__name__}: {e}")
        return None


MAX_PREV_LEN = 60  # 다시 추천할 때 함께 보내는 이전 아이템 이름 길이 제한


def _reroll_from_request(src, main_item):
    """'다른 코디 받기'(change=all) / '이 칸만 바꾸기'(change=top|bottom|shoes) 요청을 해석한다.
    이전 아이템 이름이 하나라도 없거나, 메인 아이템이 든 칸을 바꾸려 하면 일반 추천으로 처리한다."""
    change = src.get("change", "")
    if change not in ("all", *ai.SLOT_NAMES):
        return None, None
    previous = {s: (src.get(f"prev_{s}") or "").strip()[:MAX_PREV_LEN] for s in ai.SLOT_NAMES}
    if not all(previous.values()):
        return None, None
    if change in ai.SLOT_NAMES and previous[change] == main_item:
        return None, None
    return previous, change


def _keep_slots(result, previous, change):
    """한 칸만 바꾸기: AI가 다른 칸까지 바꿨더라도 나머지 두 칸은 이전 아이템으로 되돌린다."""
    for slot in ai.SLOT_NAMES:
        if slot != change and result["outfit"][slot]["name"] != previous[slot]:
            result["outfit"][slot] = {"name": previous[slot], "reason": "이전 코디에서 그대로 유지했어요."}
            result["search_queries"][slot] = previous[slot]


# ───────── 코디 추천 / 저장 ─────────
# 랜딩의 결과 예시: AI를 부르지 않고 비상용 예시 코디 + 카탈로그 일러스트로 보여준다
LANDING_EXAMPLE = ("연청 와이드 데님", "미니멀 & 클린")
LANDING_QUERIES = {"top": "화이트 옥스포드 셔츠", "bottom": "연청 와이드 데님 팬츠", "shoes": "화이트 스니커즈"}


_landing_warming = threading.Event()  # 메인화면 예시 상품을 뒤에서 찾는 중인지


def _warm_landing_products(queries):
    try:
        shop.find_products(queries)  # 찾은 결과는 shop_cache 에 저장되어 다음 접속부터 바로 쓰인다
    except Exception as e:  # noqa: BLE001
        print(f"[메인 예시 상품 가져오기 실패] {type(e).__name__}: {e}")
    finally:
        _landing_warming.clear()


def _landing_products(example):
    """메인화면 예시의 상품 사진: 캐시에 있는 무신사 상품만 바로 쓰고(접속을 기다리지 않음),
    없는 칸은 일러스트로 보여주면서 뒤에서 무신사를 검색해 캐시에 채워 둔다."""
    queries = example["search_queries"]
    products, missing = {}, {}
    for s in ("top", "bottom", "shoes"):
        try:
            prod = shop.cached_product(queries[s])
        except Exception:  # noqa: BLE001
            prod = None
        if prod:
            products[s] = prod
        else:
            missing[s] = queries[s]
            fallback = _catalog_product(s, example["outfit"][s]["name"])
            if fallback:
                products[s] = fallback
    if missing and not _landing_warming.is_set():
        _landing_warming.set()
        threading.Thread(target=_warm_landing_products, args=(missing,), daemon=True).start()
    return products


@app.route("/favicon.ico")
def favicon():
    return redirect(url_for("static", filename="favicon.svg"), code=301)


@app.route("/")
def home():
    example = ai.fallback(*LANDING_EXAMPLE)
    example["search_queries"].update(LANDING_QUERIES)  # 예시 사진이 아이템과 잘 맞도록 검색어를 직접 지정
    products = _landing_products(example)
    look = {"weather": "맑음 · 서늘함 (16~19°C)", "purpose": "캠퍼스 일상", "mood": LANDING_EXAMPLE[1],
            "main_item": LANDING_EXAMPLE[0], "basics": []}
    return render_template("landing.html", moods=MOODS, mood_images=MOOD_IMAGES, example=example, products=products, look=look)


@app.route("/style")
def index():
    return _render_index(_default_form(request.args.get("mood")))


@app.route("/recommend", methods=["POST"])
def recommend():
    form = _form_from_request(request.form)
    error = _validate(form)
    if error:
        flash(error)
        return _render_index(form, status=400)

    # 한 사람이 버튼을 계속 눌러 Gemini 무료 사용량을 다 쓰지 못하게 IP별로 제한
    ip = client_ip()
    allowed, wait = limiter.hit_all([(f"rec-min:{ip}", RATE_PER_MIN, 60), (f"rec-day:{ip}", RATE_PER_DAY, 86400)])
    if not allowed:
        if wait > 3600:
            flash("오늘 받을 수 있는 추천 횟수를 모두 사용했어요. 내일 다시 이용해 주세요.")
        else:
            flash(f"짧은 시간에 너무 많이 요청했어요. {wait}초 뒤에 다시 시도해 주세요.")
        return _render_index(form, status=429)

    weather_text = _weather_text(form["weather"], form["temp"])
    previous, change = _reroll_from_request(request.form, form["main_item"])
    meta = {}
    fallback_used = False
    if db.get_setting("ai_enabled", "1") == "0":
        # 관리자가 AI를 꺼 둠 (비상 모드 시연·점검용): Gemini 를 부르지 않고 예시 코디를 보여준다
        meta = {"model": "", "ms": 0, "error": "관리자가 AI를 꺼 둠"}
        result = ai.fallback(form["main_item"], form["mood"])
        fallback_used = True
    elif not ai_daily.hit(GLOBAL_DAILY_CAP):
        # 서버 전체 하루 AI 호출 상한에 도달: Gemini 를 부르지 않고 예시 코디로 대체 (비상 모드)
        meta = {"model": "", "ms": 0, "error": "서버 일일 AI 호출 상한 도달"}
        result = ai.fallback(form["main_item"], form["mood"])
        fallback_used = True
    else:
        try:
            result = ai.recommend(weather_text, form["purpose"], form["mood"], form["main_item"], form["basics"], meta=meta,
                                  height=int(form["height"]) if form["height"] else None, fit=form["fit"],
                                  previous=previous, change=change)
        except ai.AIError:
            # 비상 모드: AI가 막혀도 오류 화면 대신 입력에 맞춘 예시 코디를 보여준다 (저장은 막음)
            result = ai.fallback(form["main_item"], form["mood"])
            fallback_used = True
    if change in ai.SLOT_NAMES:
        _keep_slots(result, previous, change)
    log_id = _log_ai(form, weather_text, "fallback" if fallback_used else "ok", meta, result)
    if log_id and not fallback_used:  # 방금 받은 추천만 이 브라우저에서 평가할 수 있게 허용
        session["rate_ids"] = (session.get("rate_ids", []) + [log_id])[-MAX_RATABLE:]

    look = {
        "weather": weather_text, "purpose": form["purpose"], "mood": form["mood"],
        "main_item": form["main_item"], "basics": form["basics"],
    }
    return _render_index(form, result=result, look=look, result_json=json.dumps(result, ensure_ascii=False),
                         fallback_used=fallback_used, log_id=None if fallback_used else log_id)


@app.route("/feedback", methods=["POST"])
def feedback():
    """👍/👎 평가 저장 (JSON 응답). 같은 추천을 다시 누르면 평가가 바뀐다."""
    try:
        log_id = int(request.form.get("log_id", ""))
    except ValueError:
        return jsonify(ok=False, message="잘못된 요청이에요."), 400
    if log_id not in session.get("rate_ids", []):  # 내가 받은 추천만 평가 가능
        return jsonify(ok=False, message="평가할 수 없는 추천이에요."), 403

    rating = {"up": 1, "down": -1}.get(request.form.get("rating", ""))
    if rating is None:
        return jsonify(ok=False, message="잘못된 요청이에요."), 400
    reason = request.form.get("reason", "")
    if rating == 1 or reason not in REASONS:  # 👍 에는 이유가 없고, 목록에 없는 이유는 버림
        reason = ""

    try:
        saved = db.set_rating(log_id, rating, reason)
    except Exception as e:  # noqa: BLE001
        print(f"[평가 저장 실패] {type(e).__name__}: {e}")
        return jsonify(ok=False, message="저장에 실패했어요. 잠시 후 다시 시도해 주세요."), 500
    if not saved:
        return jsonify(ok=False, message="평가할 수 없는 추천이에요."), 404
    return jsonify(ok=True)


@app.route("/save", methods=["POST"])
@login_required
def save():
    form = _form_from_request(request.form)
    error = _validate(form)
    try:
        result = ai._normalize(json.loads(request.form.get("result_json", "")))  # 저장 전에 모양을 한 번 더 검증
    except (ValueError, ai.AIError):
        result = None
    if error or result is None:
        flash("저장할 코디 정보가 올바르지 않아요. 다시 추천받아 주세요.")
        return redirect(url_for("index"))

    look_id = db.add_look(
        g.user["id"], _weather_text(form["weather"], form["temp"]), form["purpose"], form["mood"],
        form["main_item"], ",".join(form["basics"]), json.dumps(result, ensure_ascii=False),
    )
    flash("나만의 룩북에 저장했어요!", "ok")
    return redirect(url_for("detail", look_id=look_id))


# ───────── 보관함 (로그인 필요, 내 것만 보임) ─────────
@app.route("/saved")
@login_required
def saved():
    items = []
    for row in db.list_looks(g.user["id"]):
        try:
            result = json.loads(row["result_json"])
        except ValueError:
            result = None
        items.append({"row": row, "summary": (result or {}).get("summary", ""), "result": result,
                      "thumbs": _cached_thumbs(result) if result else {}})
    return render_template("saved.html", items=items)


def _cached_thumbs(result):
    """룩북 목록 썸네일: 캐시에 있는 무신사 사진만 쓰고(목록이 느려지지 않게), 없으면 카탈로그 일러스트."""
    thumbs = {}
    for s in ("top", "bottom", "shoes"):
        name = result["outfit"][s]["name"]
        try:
            prod = shop.cached_product(result.get("search_queries", {}).get(s) or name)
        except Exception:  # noqa: BLE001
            prod = None
        prod = prod or _catalog_product(s, name)
        if prod:
            thumbs[s] = prod
    return thumbs


@app.route("/saved/<int:look_id>")
@login_required
def detail(look_id):
    row = db.get_look(look_id, g.user["id"])
    if row is None:
        abort(404)
    look, result = _look_view(row)
    return render_template("detail.html", look=look, result=result, row=row, products=_products_for(result))


@app.route("/saved/<int:look_id>/delete", methods=["POST"])
@login_required
def delete(look_id):
    db.delete_look(look_id, g.user["id"])
    flash("룩북에서 삭제했어요.", "ok")
    return redirect(url_for("saved"))


# ───────── 코디 공유 링크 (로그인 없이 볼 수 있는 읽기 전용 페이지) ─────────
SHARE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,32}$")


def _look_view(row):
    result = json.loads(row["result_json"])
    look = {
        "weather": row["weather"], "purpose": row["purpose"], "mood": row["mood"],
        "main_item": row["main_item"], "basics": [b for b in row["basics"].split(",") if b],
    }
    return look, result


@app.route("/saved/<int:look_id>/share", methods=["POST"])
@login_required
def share_look(look_id):
    row = db.get_look(look_id, g.user["id"])
    if row is None:
        abort(404)
    if not row["share_token"]:
        db.set_share_token(look_id, g.user["id"], secrets.token_urlsafe(16))
        flash("공유 링크를 만들었어요. 링크를 가진 사람은 로그인 없이 이 코디를 볼 수 있어요.", "ok")
    return redirect(url_for("detail", look_id=look_id))


@app.route("/saved/<int:look_id>/unshare", methods=["POST"])
@login_required
def unshare_look(look_id):
    if not db.set_share_token(look_id, g.user["id"], None):
        abort(404)
    flash("공유를 껐어요. 이전 링크로는 더 이상 볼 수 없어요.", "ok")
    return redirect(url_for("detail", look_id=look_id))


@app.route("/s/<token>")
def shared(token):
    row = db.get_shared_look(token) if SHARE_TOKEN_RE.match(token) else None
    if row is None:
        abort(404)
    look, result = _look_view(row)
    return render_template("shared.html", look=look, result=result, row=row, products=_products_for(result))


# ───────── 회원가입 / 로그인 / 로그아웃 ─────────
def _start_session(user_id):
    session.clear()  # 로그인 전 세션을 버리고 새로 시작 (세션 고정 공격 방지)
    session["user_id"] = user_id


@app.route("/register", methods=["GET", "POST"])
def register():
    if g.user:
        return redirect(url_for("index"))
    if request.method == "GET":
        return render_template("register.html", username="")

    username = (request.form.get("username") or "").strip()
    password = request.form.get("password") or ""
    password2 = request.form.get("password2") or ""

    error = None
    if not USERNAME_RE.match(username):
        error = "아이디는 3~20자의 한글, 영문, 숫자, 밑줄(_)만 쓸 수 있어요."
    elif len(password) < MIN_PASSWORD_LEN or len(password) > MAX_PASSWORD_LEN:
        error = f"비밀번호는 {MIN_PASSWORD_LEN}자 이상으로 만들어 주세요."
    elif password != password2:
        error = "비밀번호 확인이 일치하지 않아요."
    if error:
        flash(error)
        return render_template("register.html", username=username), 400

    allowed, wait = limiter.hit(f"reg:{client_ip()}", REGISTER_PER_HOUR, 3600)
    if not allowed:
        flash("짧은 시간에 가입 요청이 너무 많아요. 잠시 후 다시 시도해 주세요.")
        return render_template("register.html", username=username), 429

    user_id = db.create_user(username, generate_password_hash(password))
    if user_id is None:
        flash("이미 사용 중인 아이디예요.")
        return render_template("register.html", username=username), 409

    _start_session(user_id)
    flash(f"{username}님, 가입을 환영해요!", "ok")
    return redirect(url_for("index"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("index"))
    if request.method == "GET":
        return render_template("login.html", username="")

    username = (request.form.get("username") or "").strip()
    password = request.form.get("password") or ""

    # 비밀번호를 계속 바꿔 넣어 보는 공격 방지: 잠긴 동안에는 맞는 비밀번호도 받지 않음
    user_key, ip_key = f"login-user:{username.lower()[:50]}", f"login-ip:{client_ip()}"
    wait = max(limiter.retry_after(user_key, LOGIN_MAX_FAILS, LOGIN_WINDOW),
               limiter.retry_after(ip_key, LOGIN_IP_MAX_FAILS, LOGIN_WINDOW))
    if wait:
        flash(f"로그인 시도가 너무 많아요. {-(-wait // 60)}분 뒤에 다시 시도해 주세요.")
        return render_template("login.html", username=username), 429

    user = db.get_user_by_username(username)
    # 아이디가 없어도 해시 비교를 한 번 해서, 응답 시간으로 아이디 존재 여부를 알아내지 못하게 함
    valid = check_password_hash(user["password_hash"] if user else DUMMY_HASH, password)
    if not user or not valid:
        limiter.add(user_key)
        limiter.add(ip_key)
        flash("아이디 또는 비밀번호가 올바르지 않아요.")
        return render_template("login.html", username=username), 401

    limiter.reset(user_key)
    _start_session(user["id"])
    flash(f"{user['username']}님, 어서 오세요!", "ok")
    return redirect(url_for("index"))


# ───────── 내 정보: 비밀번호 변경 / 회원 탈퇴 ─────────
def _check_current_password(password):
    """현재 비밀번호 확인. 15분에 5번까지만 틀릴 수 있다. (맞음 여부, 잠금 남은 초)"""
    key = f"pw-user:{g.user['id']}"
    wait = limiter.retry_after(key, LOGIN_MAX_FAILS, LOGIN_WINDOW)
    if wait:
        return False, wait
    user = db.get_user_by_username(g.user["username"])
    if user and check_password_hash(user["password_hash"], password):
        limiter.reset(key)
        return True, 0
    limiter.add(key)
    return False, 0


def _is_admin_account(user):
    return bool(ADMIN_USERNAME and user["username"].lower() == ADMIN_USERNAME.lower())


@app.route("/account")
@login_required
def account():
    return render_template("account.html", looks=db.count_looks(g.user["id"]), admin_account=_is_admin_account(g.user))


@app.route("/account/password", methods=["POST"])
@login_required
def account_password():
    current = request.form.get("current") or ""
    new = request.form.get("new") or ""
    new2 = request.form.get("new2") or ""
    ok, wait = _check_current_password(current)
    if wait:
        flash(f"비밀번호를 너무 많이 틀렸어요. {-(-wait // 60)}분 뒤에 다시 시도해 주세요.")
    elif not ok:
        flash("현재 비밀번호가 올바르지 않아요.")
    elif not (MIN_PASSWORD_LEN <= len(new) <= MAX_PASSWORD_LEN):
        flash(f"새 비밀번호는 {MIN_PASSWORD_LEN}자 이상으로 만들어 주세요.")
    elif new != new2:
        flash("새 비밀번호가 서로 달라요. 다시 입력해 주세요.")
    elif new == current:
        flash("지금 쓰는 비밀번호와 다른 비밀번호로 바꿔 주세요.")
    else:
        db.set_password(g.user["id"], generate_password_hash(new))
        flash("비밀번호를 바꿨어요.", "ok")
    return redirect(url_for("account"))


@app.route("/account/delete", methods=["POST"])
@login_required
def account_delete():
    if _is_admin_account(g.user):
        flash("관리자 계정은 탈퇴할 수 없어요.")
        return redirect(url_for("account"))
    ok, wait = _check_current_password(request.form.get("password") or "")
    if wait:
        flash(f"비밀번호를 너무 많이 틀렸어요. {-(-wait // 60)}분 뒤에 다시 시도해 주세요.")
        return redirect(url_for("account"))
    if not ok:
        flash("비밀번호가 올바르지 않아 탈퇴하지 않았어요.")
        return redirect(url_for("account"))
    db.delete_user(g.user["id"])
    session.clear()
    flash("탈퇴했어요. 저장한 코디도 모두 지웠어요. 그동안 이용해 주셔서 고마워요.", "ok")
    return redirect(url_for("home"))


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("로그아웃했어요.", "ok")
    return redirect(url_for("home"))


# ───────── 관리자: AI 호출 기록 (검증 기록용) ─────────
@app.route("/admin/logs")
@admin_required
def admin_logs():
    return render_template("admin_logs.html", stats=db.ai_log_stats(), logs=db.list_ai_logs(200))


def _csv_safe(value):
    """엑셀에서 열 때 수식으로 실행되지 않도록 =,+,-,@ 로 시작하는 값 앞에 ' 를 붙인다."""
    text = str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@app.route("/admin/logs.csv")
@admin_required
def admin_logs_csv():
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["id", "시각", "결과", "모델", "걸린시간(ms)", "평가", "평가사유", "날씨", "목적", "무드", "메인아이템", "요약", "오류"])
    for r in db.list_ai_logs(5000):
        rating = {1: "좋아요", -1: "별로예요"}.get(r["rating"], "")
        writer.writerow([_csv_safe(v) for v in (r["id"], r["created_at"], r["status"], r["model"], r["ms"], rating, r["reason"],
                                               r["weather"], r["purpose"], r["mood"], r["main_item"], r["summary"], r["error"])])
    body = "\ufeff" + out.getvalue()  # BOM: 엑셀에서 한글이 깨지지 않게
    return Response(body, mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=ai_logs.csv"})


# ───────── 관리자: 대시보드 / 회원 관리 / 서비스 설정 ─────────
@app.route("/admin")
@admin_required
def admin_dashboard():
    return render_template("admin_dashboard.html", o=db.admin_overview(), ai_enabled=db.get_setting("ai_enabled", "1") == "1")


@app.route("/admin/users")
@admin_required
def admin_users():
    return render_template("admin_users.html", users=db.list_users_admin(), me=g.user["id"], admin_name=ADMIN_USERNAME)


@app.route("/admin/users/<int:user_id>/delete", methods=["POST"])
@admin_required
def admin_delete_user(user_id):
    target = db.get_user(user_id)
    if target is None:
        abort(404)
    if target["id"] == g.user["id"] or (ADMIN_USERNAME and target["username"].lower() == ADMIN_USERNAME.lower()):
        flash("관리자 계정은 삭제할 수 없어요.")
        return redirect(url_for("admin_users"))
    db.delete_user(user_id)
    flash(f"{target['username']} 회원과 저장한 코디를 삭제했어요.", "ok")
    return redirect(url_for("admin_users"))


@app.route("/admin/settings")
@admin_required
def admin_settings():
    return render_template(
        "admin_settings.html", ai_enabled=db.get_setting("ai_enabled", "1") == "1", cache_count=db.shop_cache_count(),
        daily_used=ai_daily.count(), daily_cap=GLOBAL_DAILY_CAP,
        rate_per_min=RATE_PER_MIN, rate_per_day=RATE_PER_DAY,
    )


@app.route("/admin/settings/ai", methods=["POST"])
@admin_required
def admin_toggle_ai():
    on = request.form.get("enabled") == "1"
    db.set_setting("ai_enabled", "1" if on else "0")
    flash("AI를 켰어요. 이제 Gemini가 코디를 만들어요." if on else "AI를 껐어요. 추천은 예시 코디(비상 모드)로 나와요.", "ok")
    return redirect(url_for("admin_settings"))


@app.route("/admin/settings/cache/clear", methods=["POST"])
@admin_required
def admin_clear_cache():
    n = db.clear_shop_cache()
    flash(f"상품 캐시 {n}건을 비웠어요. 다음 추천부터 무신사에서 새로 찾아요.", "ok")
    return redirect(url_for("admin_settings"))


# ───────── 오류 화면 ─────────
@app.errorhandler(400)
def bad_request(_e):
    return render_template("message.html", title="요청이 만료되었어요", text="화면을 새로고침한 뒤 다시 시도해 주세요."), 400


@app.errorhandler(404)
def not_found(_e):
    return render_template("message.html", title="페이지를 찾을 수 없어요", text="주소를 다시 확인해 주세요."), 404


@app.errorhandler(413)
def too_large(_e):
    return render_template("message.html", title="입력이 너무 커요", text="내용을 줄여서 다시 시도해 주세요."), 413


# ───────── 발표/시연용 데모 계정 ─────────
DEMO_LOOKS = [  # (날씨, 기온, 목적, 무드, 메인 아이템)
    ("맑음", "쌀쌀함 (10~15°C)", "캠퍼스 일상", "스트릿 & 고프코어", "와이드 차콜 파라슈트 카고 팬츠"),
    ("흐림", "서늘함 (16~19°C)", "카페·전시 외출", "미니멀 & 클린", "오버사이즈 회색 후드티"),
    ("맑음", "따뜻함 (20~25°C)", "데이트·소개팅", "시티보이 & 아메카지", "연청 와이드 데님"),
]


def ensure_demo_account():
    """DEMO_USERNAME / DEMO_PASSWORD 환경변수가 있으면 데모 계정과 예시 보관함을 만든다.
    Render 무료 플랜은 재시작 때 DB 가 초기화될 수 있어서, 서버가 켜질 때마다 없으면 다시 만든다."""
    name = os.environ.get("DEMO_USERNAME", "").strip()
    password = os.environ.get("DEMO_PASSWORD", "")
    if not name or not password:
        return
    if not USERNAME_RE.match(name) or len(password) < MIN_PASSWORD_LEN:
        print("[데모 계정] DEMO_USERNAME(3~20자) 또는 DEMO_PASSWORD(8자 이상) 형식이 올바르지 않아 건너뜀")
        return
    if db.get_user_by_username(name):
        return
    user_id = db.create_user(name, generate_password_hash(password))
    if user_id is None:
        return
    for weather, temp, purpose, mood, item in DEMO_LOOKS:
        result = ai.fallback(item, mood)
        result["summary"] = f"{item}{ai._eul_reul(item)} 중심으로 {mood} 분위기를 살린 저장 코디예요."
        db.add_look(user_id, _weather_text(weather, temp), purpose, mood, item, "", json.dumps(result, ensure_ascii=False))
    print(f"[데모 계정] '{name}' 계정과 예시 코디 {len(DEMO_LOOKS)}개를 만들었어요.")


ensure_demo_account()


def ensure_admin_account():
    """ADMIN_USERNAME + ADMIN_PASSWORD 환경변수가 있으면 관리자 계정을 만든다 (이미 있으면 비밀번호를 환경변수 값으로 맞춤).
    Render 무료 플랜은 재배포 때 DB 가 초기화되므로, 서버가 켜질 때마다 관리자 계정이 다시 생긴다."""
    password = os.environ.get("ADMIN_PASSWORD", "")
    if not ADMIN_USERNAME or not password:
        return
    if not USERNAME_RE.match(ADMIN_USERNAME) or not (MIN_PASSWORD_LEN <= len(password) <= MAX_PASSWORD_LEN):
        print(f"[관리자 계정] ADMIN_USERNAME(3~20자) 또는 ADMIN_PASSWORD({MIN_PASSWORD_LEN}자 이상) 형식이 올바르지 않아 건너뜀")
        return
    user = db.get_user_by_username(ADMIN_USERNAME)
    if user is None:
        db.create_user(ADMIN_USERNAME, generate_password_hash(password))
        print(f"[관리자 계정] '{ADMIN_USERNAME}' 계정을 만들었어요.")
    elif not check_password_hash(user["password_hash"], password):
        db.set_password(user["id"], generate_password_hash(password))
        print(f"[관리자 계정] '{ADMIN_USERNAME}' 비밀번호를 ADMIN_PASSWORD 값으로 바꿨어요.")


ensure_admin_account()


if __name__ == "__main__":
    app.run(debug=not IS_PROD)
