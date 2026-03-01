"""
Авторизация через данные сессии из Chrome-расширения.

Вместо обычного логина (email + пароль) использует cookies и CSRF-токен,
которые расширение извлекает из открытой вкладки mangabuff.ru.

При истечении сессии (419 / редирект на /login) автоматически запрашивает
обновление страницы через расширение и получает свежие данные.
"""

import time
import requests
from typing import Optional

from config import BASE_URL, REQUEST_TIMEOUT
from rate_limiter import RateLimitedSession, get_rate_limiter
from session_bridge import SessionBridge
from logger import get_logger


# ---------------------------------------------------------------------------
# Применение данных к сессии
# ---------------------------------------------------------------------------

def apply_session_data(raw_session: requests.Session, data: dict) -> None:
    """
    Переносит cookies, User-Agent и CSRF-токен из данных расширения
    в существующую requests.Session (не создаёт новый объект).

    Args:
        raw_session: requests.Session (без RateLimitedSession обёртки)
        data: Словарь от расширения: all_cookies, csrf_token, user_agent
    """
    # ── Cookies ──────────────────────────────────────────────────────────
    raw_session.cookies.clear()
    for c in data.get("all_cookies", []):
        try:
            raw_session.cookies.set(
                c["name"],
                c["value"],
                domain=c.get("domain", "mangabuff.ru"),
                path=c.get("path", "/"),
            )
        except Exception:
            pass  # Некорректный cookie — пропускаем

    # ── Заголовки ────────────────────────────────────────────────────────
    user_agent = data.get("user_agent", "")
    csrf_token = data.get("csrf_token", "")

    if user_agent:
        raw_session.headers.update({"User-Agent": user_agent})
    if csrf_token:
        raw_session.headers.update({
            "X-CSRF-TOKEN": csrf_token,
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ru,en;q=0.8",
        })


def _has_session_cookie(session: requests.Session) -> bool:
    """Проверяет наличие основного cookie сессии."""
    return "mangabuff_session" in session.cookies


# ---------------------------------------------------------------------------
# Создание сессии из браузера
# ---------------------------------------------------------------------------

def create_session_from_browser(bridge: SessionBridge) -> Optional[RateLimitedSession]:
    """
    Ожидает данные от Chrome-расширения и создаёт авторизованную сессию.

    Args:
        bridge: Запущенный SessionBridge

    Returns:
        RateLimitedSession или None при ошибке
    """
    logger = get_logger()

    print("\n⏳ Ожидание данных сессии от Chrome-расширения...")
    print("   📌 Убедитесь что:")
    print("      1. Расширение 'MangaBuff Bridge' установлено в Chrome")
    print("      2. Вкладка https://mangabuff.ru открыта и вы авторизованы")
    print("      3. Иконка расширения активна (не серая)\n")

    data = bridge.wait_for_session(timeout=120)
    if not data:
        logger.error("Таймаут ожидания сессии от расширения (120 сек)")
        print("❌ Данные сессии не получены за 120 секунд.")
        print("   Откройте вкладку mangabuff.ru и убедитесь что расширение активно.")
        return None

    raw_session = requests.Session()
    apply_session_data(raw_session, data)

    if not _has_session_cookie(raw_session):
        logger.error("Cookie mangabuff_session отсутствует — возможно не авторизованы")
        print("❌ Cookie mangabuff_session не найден.")
        print("   Войдите в аккаунт на сайте mangabuff.ru и попробуйте снова.")
        return None

    logger.info(f"Сессия создана из браузера (UA: {data.get('user_agent', '')[:50]}...)")
    print(f"✅ Сессия создана из браузера")
    print(f"   User-Agent: {data.get('user_agent', '')[:60]}...")
    print(f"   CSRF-токен: {data.get('csrf_token', '')[:16]}...\n")

    rate_limited = RateLimitedSession(raw_session)
    return rate_limited


# ---------------------------------------------------------------------------
# Менеджер автообновления сессии
# ---------------------------------------------------------------------------

class BrowserSessionManager:
    """
    Следит за актуальностью сессии браузера.

    При получении 419 / редиректа на /login автоматически:
      1. Запрашивает у расширения обновление вкладки
      2. Ждёт новые cookie/CSRF
      3. Применяет их к существующей сессии (объект не пересоздаётся)
    """

    MAX_REFRESH_ATTEMPTS = 3
    REFRESH_WAIT_TIMEOUT = 60

    def __init__(self, bridge: SessionBridge, session: RateLimitedSession):
        self.bridge = bridge
        self.session = session
        self.logger = get_logger()
        self._refresh_lock = False  # защита от рекурсивных вызовов

        # Регистрируем callback в RateLimitedSession
        self.session._expiry_callback = self._on_session_expired

    # ------------------------------------------------------------------

    def _on_session_expired(self) -> bool:
        """
        Вызывается из RateLimitedSession при обнаружении истёкшей сессии.

        Returns:
            True — сессия успешно обновлена, можно повторить запрос
            False — не удалось обновить
        """
        if self._refresh_lock:
            return False  # Уже обновляем — не рекурсируем

        self._refresh_lock = True
        try:
            return self._do_refresh()
        finally:
            self._refresh_lock = False

    def _do_refresh(self) -> bool:
        self.logger.warning("Сессия истекла — запрашиваем обновление через расширение")
        print("\n⚠️  Сессия истекла!")

        for attempt in range(1, self.MAX_REFRESH_ATTEMPTS + 1):
            print(f"🔄 Попытка обновления {attempt}/{self.MAX_REFRESH_ATTEMPTS}...")

            self.bridge.request_refresh()

            print(f"⏳ Ожидание ответа от расширения (до {self.REFRESH_WAIT_TIMEOUT}с)...")
            data = self.bridge.wait_for_session(timeout=self.REFRESH_WAIT_TIMEOUT)

            if data and "mangabuff_session" in {c["name"] for c in data.get("all_cookies", [])}:
                apply_session_data(self.session._session, data)
                self.logger.info(f"Сессия обновлена через расширение (попытка {attempt})")
                print("✅ Сессия обновлена!\n")
                return True

            self.logger.warning(f"Попытка {attempt} не дала рабочую сессию")
            print(f"   ⚠️  Попытка {attempt}: данные получены, но сессия не активна")
            time.sleep(3)

        self.logger.error("Не удалось обновить сессию после всех попыток")
        print("❌ Не удалось обновить сессию. Убедитесь что вы авторизованы на сайте.\n")
        return False

    def check_and_refresh(self) -> bool:
        """Принудительная проверка и обновление сессии."""
        return self._do_refresh()