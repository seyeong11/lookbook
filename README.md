# 오늘의 룩북

날씨, 외출 목적, 입고 싶은 옷 하나를 입력하면 Gemini가 쉬운 말로 코디를 추천해 주는 Flask 웹서비스.

- 배포 주소: https://lookbook-1-kyct.onrender.com/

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
- `shop.py` 무신사 실제 상품 가져오기: AI 검색어로 무신사 검색 → 첫 상품(광고·품절 제외)의 사진·브랜드·가격·링크. 결과는 SQLite `shop_cache` 에 3일 캐시
- `catalog.py` 상품 카탈로그 (무신사에서 못 가져올 때 대표색 일러스트로 대신 표시) → `db.py` 의 `products`/`product_keywords` 테이블. AI 추천 아이템 이름을 키워드 가중치 SQL 로 같은 칸의 상품에 매핑 (`db.match_product`)
- 상품 사진: `static/img/products/<code>.jpg` 를 넣으면 사진, 없으면 대표색 일러스트 표시 (`products.image` 에 URL 도 가능)
- `templates/`, `static/style.css` 화면

## 배포 (Render)
GitHub 연결 → Build `pip install -r requirements.txt` → Start `gunicorn app:app`
→ 환경변수 `GEMINI_API_KEY`, `SECRET_KEY` 등록

## 사진 출처
무드 선택 카드의 사진은 [Pexels](https://www.pexels.com) 무료 사진입니다. (Pexels 라이선스: 무료 사용 가능)
- 스트릿 & 고프코어: Brian Jiz (`pexels-brianjiz-13277217`)
- 미니멀 & 클린: Shreyash Patil (`pexels-shreyashpatil-19101328`)
- 시티보이 & 아메카지: Mikhail Nilov (`pexels-mikhail-nilov-7682118`)
- 댄디 & 비즈니스 캐주얼: Automne Noble (`pexels-automnenoble-4687038`)
