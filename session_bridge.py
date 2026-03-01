"""
Мост между Chrome-расширением и Python-приложением.

Запускает локальный HTTP-сервер на localhost:8765, который:
  - Принимает данные сессии (cookies, CSRF-токен, User-Agent) от расширения
  - Сообщает расширению когда нужно обновить страницу
  - Следит за актуальностью сессии
"""

import json
import threading
import time
from http.server import HTTPServer, BaseHTTPRequestHandler
from typing import Optional, Callable
from logger import get_logger


# ---------------------------------------------------------------------------
# HTTP Handler
# ---------------------------------------------------------------------------

class _BridgeHandler(BaseHTTPRequestHandler):
    """HTTP-обработчик для общения с расширением."""

    def do_POST(self):
        if self.path == "/update_session":
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(length)
                data = json.loads(body)
                self.server.bridge._on_session_received(data)
                self._send(200, b"OK")
            except Exception as e:
                self._send(500, str(e).encode())
        else:
            self._send(404, b"Not Found")

    def do_GET(self):
        if self.path == "/check_refresh":
            refresh = self.server.bridge._consume_refresh()
            self._send(200, json.dumps({"refresh_needed": refresh}).encode(), "application/json")
        elif self.path == "/status":
            status = {
                "running": True,
                "has_session": self.server.bridge.is_session_ready(),
                "last_update": self.server.bridge.last_update_time,
            }
            self._send(200, json.dumps(status).encode(), "application/json")
        elif self.path in ("/", "/index.html"):
            self._send(200, self._build_status_page(), "text/html; charset=utf-8")
        else:
            self._send(404, b"Not Found")

    # ── Status page ───────────────────────────────────────────────────────

    def _build_status_page(self) -> bytes:
        bridge = self.server.bridge
        has_session = bridge.is_session_ready()
        last_update = bridge.last_update_time

        if last_update:
            import time as _time
            ago = int(_time.time() - last_update)
            last_str = f"{ago} сек назад"
        else:
            last_str = "нет данных"

        session_badge = (
            '<span class="badge ok">✅ Активна</span>' if has_session
            else '<span class="badge warn">⏳ Ожидание от расширения</span>'
        )

        html = f"""<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="UTF-8">
  <meta http-equiv="refresh" content="5">
  <title>MangaBuff Session Bridge</title>
  <style>
    body {{ font-family: -apple-system, Arial, sans-serif; background: #f0f2f5;
           display: flex; justify-content: center; padding: 40px 16px; margin: 0; }}
    .card {{ background: #fff; border-radius: 12px; padding: 32px 36px;
             box-shadow: 0 2px 12px rgba(0,0,0,.08); max-width: 480px; width: 100%; }}
    h2 {{ margin: 0 0 24px; font-size: 20px; color: #1a1a2e; }}
    .row {{ display: flex; justify-content: space-between; align-items: center;
            padding: 10px 0; border-bottom: 1px solid #f0f0f0; font-size: 14px; }}
    .row:last-of-type {{ border-bottom: none; }}
    .label {{ color: #666; }}
    .badge {{ padding: 3px 10px; border-radius: 12px; font-size: 12px; font-weight: 600; }}
    .ok   {{ background: #d4edda; color: #155724; }}
    .warn {{ background: #fff3cd; color: #856404; }}
    .err  {{ background: #f8d7da; color: #721c24; }}
    .hint {{ margin-top: 24px; font-size: 12px; color: #888; line-height: 1.6; }}
    code  {{ background: #f4f4f4; padding: 2px 6px; border-radius: 4px; font-size: 12px; }}
    .refresh {{ font-size: 11px; color: #aaa; margin-top: 16px; text-align: right; }}
  </style>
</head>
<body>
  <div class="card">
    <h2>🔌 MangaBuff Session Bridge</h2>
    <div class="row">
      <span class="label">Статус сервера</span>
      <span class="badge ok">✅ Запущен</span>
    </div>
    <div class="row">
      <span class="label">Порт</span>
      <strong>{self.server.server_address[1]}</strong>
    </div>
    <div class="row">
      <span class="label">Сессия от расширения</span>
      {session_badge}
    </div>
    <div class="row">
      <span class="label">Последнее обновление</span>
      <span>{last_str}</span>
    </div>

    <div class="hint">
      <b>Если сессия не получена:</b><br>
      1. Убедитесь что расширение <b>MangaBuff Session Bridge</b> установлено в Chrome<br>
      2. Откройте вкладку <code>https://mangabuff.ru</code> и войдите в аккаунт<br>
      3. Нажмите на иконку расширения → <b>«Отправить сессию сейчас»</b>
    </div>
    <div class="refresh">Страница обновляется каждые 5 секунд</div>
  </div>
</body>
</html>""".encode("utf-8")
        return html

    def do_OPTIONS(self):
        """CORS preflight."""
        self.send_response(200)
        self._cors()
        self.end_headers()

    # ── helpers ──────────────────────────────────────────────────────────

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send(self, code: int, body: bytes, content_type: str = "text/plain"):
        try:
            self.send_response(code)
            self._cors()
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", len(body))
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            # Windows WinError 10053/10054: клиент закрыл соединение раньше времени.
            # Нормально для polling-запросов от расширения — просто игнорируем.
            pass
        except OSError:
            pass

    def log_message(self, *args):
        pass  # Подавляем стандартный лог


# ---------------------------------------------------------------------------
# SessionBridge
# ---------------------------------------------------------------------------

class SessionBridge:
    """
    Мост между Chrome-расширением и Python-приложением.

    Использование:
        bridge = SessionBridge()
        bridge.start()

        # Ждём первые данные от расширения
        data = bridge.wait_for_session(timeout=120)

        # Когда сессия истекла — запрашиваем обновление
        bridge.request_refresh()
        data = bridge.wait_for_session(timeout=60)
    """

    DEFAULT_PORT = 8765

    def __init__(self, port: int = DEFAULT_PORT):
        self.port = port
        self._session_data: Optional[dict] = None
        self._session_ready = threading.Event()
        self._refresh_needed = False
        self._lock = threading.Lock()
        self._server: Optional[HTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.last_update_time: float = 0.0
        # Опциональный callback при получении новых данных
        self.on_session_updated: Optional[Callable[[dict], None]] = None
        self.logger = get_logger()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> bool:
        """Запускает сервер в фоновом потоке. Возвращает True при успехе."""
        try:
            self._server = HTTPServer(("localhost", self.port), _BridgeHandler)
            self._server.bridge = self
            self._thread = threading.Thread(
                target=self._server.serve_forever,
                daemon=True,
                name="SessionBridge",
            )
            self._thread.start()
            self.logger.info(f"SessionBridge запущен на порту {self.port}")
            print(f"🌐 SessionBridge запущен: http://localhost:{self.port}")
            return True
        except OSError as e:
            self.logger.error(f"Не удалось запустить SessionBridge: {e}")
            print(f"❌ Не удалось запустить SessionBridge на порту {self.port}: {e}")
            print(f"   Возможно, порт {self.port} уже занят. Завершите предыдущий процесс.")
            return False

    def stop(self):
        """Останавливает сервер."""
        if self._server:
            self._server.shutdown()
            self.logger.info("SessionBridge остановлен")

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _on_session_received(self, data: dict):
        """Вызывается при получении новых данных от расширения."""
        with self._lock:
            self._session_data = data
            self._refresh_needed = False
            self.last_update_time = time.time()

        self._session_ready.set()
        self.logger.info("✅ Получены новые данные сессии от расширения")
        print("✅ Получены новые данные сессии от расширения")

        if self.on_session_updated:
            try:
                self.on_session_updated(data)
            except Exception as e:
                self.logger.warning(f"Ошибка в on_session_updated callback: {e}")

    def _consume_refresh(self) -> bool:
        """Возвращает флаг нужности обновления (НЕ сбрасывает)."""
        with self._lock:
            return self._refresh_needed

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def request_refresh(self):
        """
        Сообщает расширению что нужно обновить вкладку mangabuff.ru.

        Расширение опрашивает /check_refresh каждые 3 секунды.
        При получении refresh_needed=true оно перезагружает вкладку,
        после чего content.js отправит новые данные сессии.
        """
        with self._lock:
            self._refresh_needed = True
        self._session_ready.clear()
        self.logger.info("Запрошено обновление страницы через расширение")
        print("🔄 Запрошено обновление страницы через Chrome-расширение...")

    def wait_for_session(self, timeout: int = 120) -> Optional[dict]:
        """
        Ожидает получения данных сессии от расширения.

        Args:
            timeout: Максимальное время ожидания в секундах

        Returns:
            Словарь с данными сессии или None при таймауте
        """
        if self._session_ready.wait(timeout=timeout):
            with self._lock:
                return self._session_data
        self.logger.warning(f"Таймаут ожидания сессии ({timeout}с)")
        return None

    def get_session_data(self) -> Optional[dict]:
        """Немедленно возвращает текущие данные (без ожидания)."""
        with self._lock:
            return self._session_data

    def is_session_ready(self) -> bool:
        """Есть ли актуальные данные сессии."""
        return self._session_ready.is_set()

    def clear_session(self):
        """Сбрасывает данные сессии (для принудительного переполучения)."""
        with self._lock:
            self._session_data = None
        self._session_ready.clear()


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------

_global_bridge: Optional[SessionBridge] = None


def get_session_bridge(port: int = SessionBridge.DEFAULT_PORT) -> SessionBridge:
    """Возвращает (или создаёт) глобальный экземпляр SessionBridge."""
    global _global_bridge
    if _global_bridge is None:
        _global_bridge = SessionBridge(port)
    return _global_bridge