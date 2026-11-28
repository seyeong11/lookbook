"""무신사 실제 상품 가져오기.

AI 가 만든 검색어(search_queries)로 무신사 검색 페이지를 열어, 페이지에 들어 있는 상품 목록(JSON)에서
광고·품절이 아닌 첫 상품의 이름/브랜드/가격/사진/상품 링크를 꺼낸다.
같은 검색어 결과는 SQLite(shop_cache)에 저장해 두고 다시 쓴다. (db.get_shop_cache / db.set_shop_cache)
가져오기에 실패하면 None 을 돌려주고, 화면은 카탈로그 일러스트로 대신 보여준다.
"""
import json
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import db

SEARCH_URL = "https://www.musinsa.com/search/goods?keyword={q}&gf=A"
TIMEOUT = 6  # 초
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36",
    "Accept-Language": "ko-KR,ko;q=0.9",
}
_NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', re.S)


def _walk_items(node):
    """페이지 JSON 안에서 상품(goodsNo + thumbnail 이 있는 dict)을 순서대로 찾는다."""
    if isinstance(node, dict):
        if "goodsNo" in node and node.get("thumbnail") and node.get("goodsName"):
            yield node
            return
        for v in node.values():
            yield from _walk_items(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk_items(v)


def _fetch(query):
    url = SEARCH_URL.format(q=urllib.parse.quote(query))
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        html = r.read().decode("utf-8", "replace")
    m = _NEXT_DATA.search(html)
    if not m:
        return None
    for it in _walk_items(json.loads(m.group(1))):
        if it.get("isAd") or it.get("isSoldOut"):
            continue
        image = it["thumbnail"]
        if image.startswith("//"):
            image = "https:" + image
        return {
            "name": it["goodsName"],
            "brand": it.get("brandName") or "",
            "price": it.get("finalPrice") or it.get("price") or 0,
            "image": image,
            "url": it.get("goodsLinkUrl") or f"https://www.musinsa.com/products/{it['goodsNo']}",
            "source": "무신사",
        }
    return None


_STOPWORDS = {"코디", "추천", "남녀공용", "공용", "남자", "여자", "남성", "여성", "데일리"}
MAX_TRIES = 3  # 한 칸에서 무신사를 새로 검색하는 최대 횟수


def _candidates(query):
    """무신사는 긴 검색어에 결과가 없을 때가 많아서, 점점 짧게 줄인 검색어 후보를 만든다.
    예) "두툼한 밑창 운동화 코디" → "두툼한 밑창 운동화" → "밑창 운동화" → "운동화" """
    words = [w for w in query.split() if w not in _STOPWORDS]
    out = []
    for i in range(len(words)):
        cand = " ".join(words[i:])  # 앞쪽 꾸밈말부터 하나씩 뺌 (옷 종류는 보통 맨 뒤)
        if cand and cand not in out:
            out.append(cand)
    return out or [query]


def _find_one(query):
    """검색어 1개 → (캐시 여부와 무관하게) 상품 dict / None / 실패 시 예외."""
    hit, product = db.get_shop_cache(query)
    if hit:
        return product, False
    product = _fetch(query)
    db.set_shop_cache(query, product)  # 검색 결과 없음(None)도 잠시 캐시
    return product, True


def find_product(query):
    """검색어 → 실제 상품 dict (끝까지 못 찾거나 실패하면 None). 캐시를 먼저 본다."""
    query = (query or "").strip()[:60]
    if not query:
        return None
    tries = 0
    for cand in _candidates(query):
        try:
            product, fetched = _find_one(cand)
        except Exception as e:  # noqa: BLE001  네트워크 오류, 페이지 구조 변경 등 (실패는 캐시하지 않음)
            print(f"[무신사 상품 가져오기 실패] {cand}: {type(e).__name__}: {e}")
            return None
        if product:
            return product
        tries += fetched
        if tries >= MAX_TRIES:
            break
    return None


def cached_product(query):
    """캐시에 이미 있는 상품만 돌려준다 (무신사에 접속하지 않아서 바로 끝남). 없으면 None."""
    for cand in _candidates((query or "").strip()[:60]):
        hit, product = db.get_shop_cache(cand)
        if hit and product:
            return product
    return None


def find_products(queries):
    """{칸: 검색어} → {칸: 상품}. 세 칸을 동시에 가져와서 기다리는 시간을 줄인다."""
    items = [(slot, q) for slot, q in queries.items() if q]
    if not items:
        return {}
    with ThreadPoolExecutor(max_workers=len(items)) as ex:
        results = list(ex.map(lambda sq: find_product(sq[1]), items))
    return {slot: p for (slot, _), p in zip(items, results) if p}
