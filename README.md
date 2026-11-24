# 오늘의 룩북

날씨, 외출 목적, 입고 싶은 옷 하나를 입력하면 Gemini가 쉬운 말로 코디를 추천해 주는 Flask 웹서비스.

## 실행 (로컬)
```
python -m venv venv
venv\Scripts\activate          # Mac/Linux: source venv/bin/activate
pip install -r requirements.txt
copy .env.example .env         # Mac/Linux: cp .env.example .env  → 값 채우기
python app.py
```
- Gemini 없이 화면만 테스트: `.env` 에 `MOCK_AI=1`

## 구조
- `app.py` 라우트/입력 검증, `ai.py` Gemini 호출(AI 기능 전부), `db.py` SQLite 보관함
- `templates/`, `static/style.css` 화면

## 배포 (Render)
GitHub 연결 → Build `pip install -r requirements.txt` → Start `gunicorn app:app`
→ 환경변수 `GEMINI_API_KEY`, `SECRET_KEY` 등록
