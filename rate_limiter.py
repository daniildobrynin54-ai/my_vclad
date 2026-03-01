"""Rate limiter для контроля запросов к API + поддержка callback на истечение сессии."""

import time
import threading
from collections import deque
from typing import Callable, Optional, Any
from functools import wraps

from config import (
    RATE_LIMIT_PER_MINUTE,
    RATE_LIMIT_WINDOW,
    RATE_LIMIT_RETRY_DELAY,
    MAX_RETRIES,
    RETRY_DELAY
)

class RateLimiter:
    """Rate limiter с поддержкой retry для ошибок 429."""
    
    def __init__(
        self,
        max_requests: int = RATE_LIMIT_PER_MINUTE,
        window_seconds: int = RATE_LIMIT_WINDOW,
        retry_delay: int = RATE_LIMIT_RETRY_DELAY
    ):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.retry_delay = retry_delay
        self.requests = deque()
        self.lock = threading.Lock()
        self.paused_until = 0
    
    def _cleanup_old_requests(self) -> None:
        current_time = time.time()
        cutoff = current_time - self.window_seconds
        while self.requests and self.requests[0] < cutoff:
            self.requests.popleft()
    
    def _wait_if_needed(self) -> None:
        with self.lock:
            if self.paused_until > time.time():
                wait_time = self.paused_until - time.time()
                if wait_time > 0:
                    print(f"⏸️  Rate limit pause: {wait_time:.1f}s")
                    time.sleep(wait_time)
                self.paused_until = 0
            
            self._cleanup_old_requests()
            
            if len(self.requests) >= self.max_requests:
                oldest = self.requests[0]
                wait_time = (oldest + self.window_seconds) - time.time()
                if wait_time > 0:
                    print(f"⏳ Rate limit: waiting {wait_time:.1f}s")
                    time.sleep(wait_time)
                    self._cleanup_old_requests()
    
    def record_request(self) -> None:
        with self.lock:
            self.requests.append(time.time())
    
    def pause_for_429(self) -> None:
        with self.lock:
            self.paused_until = time.time() + self.retry_delay
    
    def get_current_rate(self) -> int:
        with self.lock:
            self._cleanup_old_requests()
            return len(self.requests)
    
    def wait_and_record(self) -> None:
        self._wait_if_needed()
        self.record_request()


# Глобальный rate limiter
_global_rate_limiter = RateLimiter()


def get_rate_limiter() -> RateLimiter:
    return _global_rate_limiter


def with_rate_limit(action_type: str):
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args, **kwargs) -> Any:
            limiter = get_rate_limiter()
            limiter.wait_and_record()
            return func(*args, **kwargs)
        return wrapper
    return decorator


def with_retry(
    max_attempts: int = MAX_RETRIES,
    retry_delay: float = RETRY_DELAY,
    handle_429: bool = True
):
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args, **kwargs) -> Any:
            limiter = get_rate_limiter()
            last_exception = None
            
            for attempt in range(max_attempts):
                try:
                    result = func(*args, **kwargs)
                    if handle_429 and hasattr(result, 'status_code'):
                        if result.status_code == 429:
                            limiter.pause_for_429()
                            if attempt < max_attempts - 1:
                                continue
                    return result
                except Exception as e:
                    last_exception = e
                    if attempt < max_attempts - 1:
                        wait_time = retry_delay * (2 ** attempt)
                        print(f"   Retrying in {wait_time}s...")
                        time.sleep(wait_time)
            
            if last_exception:
                raise last_exception
            return None
        return wrapper
    return decorator


class RateLimitedSession:
    """
    Wrapper для requests.Session с rate limiting и поддержкой
    автообновления сессии при истечении (browser_session режим).
    """
    
    def __init__(self, session, limiter: Optional[RateLimiter] = None):
        self._session = session
        self._limiter = limiter or get_rate_limiter()
        # Callback вызывается при обнаружении истёкшей сессии.
        # Должен вернуть True если сессия успешно обновлена (тогда запрос повторится).
        # Устанавливается из BrowserSessionManager.
        self._expiry_callback: Optional[Callable[[], bool]] = None
    
    # ------------------------------------------------------------------
    # Определение истечения сессии
    # ------------------------------------------------------------------

    def _is_session_expired(self, response) -> bool:
        """
        Проверяет, означает ли ответ истечение сессии.

        Признаки:
          - HTTP 419 (CSRF Token Expired / Session Mismatch)
          - HTTP 401 (Unauthorized)
          - Редирект на /login
          - Финальный URL содержит /login (при allow_redirects=True)
        """
        if response is None:
            return False

        status = response.status_code

        # Явные коды ошибок сессии
        if status == 419:
            return True
        if status == 401:
            return True

        # Редирект на страницу логина
        if status in (301, 302, 303, 307, 308):
            location = response.headers.get("Location", "")
            if "/login" in location:
                return True

        # Если запрос был с allow_redirects=True и попал на /login
        if status == 200:
            url = getattr(response, "url", "") or ""
            if "/login" in url and "mangabuff.ru" in url:
                return True

        return False

    # ------------------------------------------------------------------

    def _make_request(self, method: str, url: str, **kwargs):
        """Выполняет запрос с rate limiting, retry и обработкой истечения сессии."""
        for attempt in range(MAX_RETRIES):
            self._limiter.wait_and_record()
            
            try:
                response = getattr(self._session, method)(url, **kwargs)
                
                # ── 419 / истечение сессии ────────────────────────────
                if self._expiry_callback and self._is_session_expired(response):
                    refreshed = self._expiry_callback()
                    if refreshed and attempt < MAX_RETRIES - 1:
                        # Повторяем запрос с обновлёнными данными
                        continue
                    return response

                # ── 429: Rate limit ───────────────────────────────────
                if response.status_code == 429:
                    self._limiter.pause_for_429()
                    if attempt < MAX_RETRIES - 1:
                        continue
                
                return response
                
            except Exception as e:
                if attempt < MAX_RETRIES - 1:
                    wait = RETRY_DELAY * (2 ** attempt)
                    print(f"   Retrying in {wait}s...")
                    time.sleep(wait)
                else:
                    raise
        
        return None
    
    def get(self, url: str, **kwargs):
        return self._make_request('get', url, **kwargs)
    
    def post(self, url: str, **kwargs):
        return self._make_request('post', url, **kwargs)
    
    def __getattr__(self, name):
        return getattr(self._session, name)