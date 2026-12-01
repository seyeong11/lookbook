"""요청 횟수 제한 (메모리 방식).

- 서버 프로세스 하나 안에서만 동작합니다. Render 무료 플랜은 프로세스 1개라 충분하고,
  서버가 재시작되면 기록이 초기화됩니다. (워커를 여러 개 쓰면 워커마다 따로 셉니다.)
- 시간 계산은 _now / _today 를 통해서만 하므로 테스트에서 시계를 바꿔 끼울 수 있습니다.
"""
import threading
import time
from collections import deque

_now = time.monotonic
_today = lambda: time.strftime("%Y-%m-%d", time.gmtime(time.time() + 9 * 3600))  # 한국 날짜 기준

MAX_KEYS = 20000       # 기록해 두는 키 개수 상한 (공격으로 메모리가 커지는 것 방지)
MAX_PER_KEY = 2000     # 키 하나당 기록해 두는 시각 개수 상한


class Limiter:
    """키(예: IP)별로 '최근 N초 안에 몇 번'을 세는 슬라이딩 윈도우."""

    def __init__(self):
        self._hits = {}
        self._lock = threading.Lock()

    def _purge(self, key, window, now):
        q = self._hits.get(key)
        if q is None:
            return None
        while q and q[0] <= now - window:
            q.popleft()
        if not q:
            del self._hits[key]
            return None
        return q

    def _trim_keys(self, now):
        if len(self._hits) <= MAX_KEYS:
            return
        for k in [k for k, q in self._hits.items() if not q or q[-1] < now - 86400]:
            del self._hits[k]
        if len(self._hits) > MAX_KEYS:
            self._hits.clear()

    def hit_all(self, rules):
        """rules = [(key, limit, window_sec), ...]. 모두 통과해야 기록하고 (True, 0) 반환.
        하나라도 넘으면 아무것도 기록하지 않고 (False, 몇 초 뒤에 다시 가능한지) 반환."""
        with self._lock:
            now = _now()
            wait = 0
            for key, limit, window in rules:
                q = self._purge(key, window, now)
                if q is not None and len(q) >= limit:
                    wait = max(wait, int(q[0] + window - now) + 1)
            if wait:
                return False, wait
            for key, _limit, _window in rules:
                self._hits.setdefault(key, deque(maxlen=MAX_PER_KEY)).append(now)
            self._trim_keys(now)
            return True, 0

    def hit(self, key, limit, window):
        return self.hit_all([(key, limit, window)])

    # ----- 실패 횟수 세기용 (로그인 잠금) -----
    def add(self, key):
        with self._lock:
            now = _now()
            self._hits.setdefault(key, deque(maxlen=MAX_PER_KEY)).append(now)
            self._trim_keys(now)

    def count(self, key, window):
        with self._lock:
            q = self._purge(key, window, _now())
            return len(q) if q else 0

    def retry_after(self, key, limit, window):
        """limit 번 이상 쌓였을 때, 가장 오래된 기록이 빠지기까지 남은 초. 아직 아니면 0."""
        with self._lock:
            now = _now()
            q = self._purge(key, window, now)
            if q is None or len(q) < limit:
                return 0
            return int(q[0] + window - now) + 1

    def reset(self, key):
        with self._lock:
            self._hits.pop(key, None)


class DailyCounter:
    """하루(서버 날짜 기준) 전체 호출 수 상한. 날짜가 바뀌면 0부터 다시 센다."""

    def __init__(self):
        self._day = ""
        self._n = 0
        self._lock = threading.Lock()

    def hit(self, cap):
        with self._lock:
            today = _today()
            if today != self._day:
                self._day, self._n = today, 0
            if self._n >= cap:
                return False
            self._n += 1
            return True

    def count(self):
        """오늘 사용한 횟수 (관리자 화면 표시용)."""
        with self._lock:
            return self._n if self._day == _today() else 0
