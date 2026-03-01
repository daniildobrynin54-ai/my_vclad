/**
 * MangaBuff Session Bridge — Popup script
 */

const BRIDGE_URL = 'http://localhost:8765';

const serverStatus  = document.getElementById('serverStatus');
const sessionStatus = document.getElementById('sessionStatus');
const log           = document.getElementById('log');
const sendBtn       = document.getElementById('sendBtn');
const refreshBtn    = document.getElementById('refreshBtn');

function setLog(text) { log.textContent = text; }

// ---------------------------------------------------------------------------
// Проверка статуса Python-сервера
// ---------------------------------------------------------------------------

async function checkStatus() {
  try {
    const resp = await fetch(`${BRIDGE_URL}/status`, { signal: AbortSignal.timeout(2000) });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);

    const data = await resp.json();

    serverStatus.textContent = '✅ Запущен';
    serverStatus.className = 'badge badge-ok';

    if (data.has_session) {
      const ago = data.last_update
        ? Math.round((Date.now() / 1000 - data.last_update)) + 'с назад'
        : 'неизвестно';
      sessionStatus.textContent = `✅ Есть (${ago})`;
      sessionStatus.className = 'badge badge-ok';
    } else {
      sessionStatus.textContent = '⏳ Ожидание';
      sessionStatus.className = 'badge badge-warn';
    }

    setLog('Сервер доступен. Всё работает.');

  } catch (e) {
    serverStatus.textContent = '❌ Не запущен';
    serverStatus.className = 'badge badge-err';
    sessionStatus.textContent = '—';
    sessionStatus.className = 'badge badge-warn';
    setLog(`Ошибка: ${e.message}\n\nЗапустите Python-приложение:\n  python main.py --browser_session ...`);
  }
}

// ---------------------------------------------------------------------------
// Кнопка: отправить сессию сейчас
// ---------------------------------------------------------------------------

sendBtn.addEventListener('click', async () => {
  sendBtn.disabled = true;
  sendBtn.textContent = '⏳ Отправка...';
  setLog('Поиск вкладки mangabuff.ru...');

  try {
    const tabs = await chrome.tabs.query({ url: 'https://mangabuff.ru/*' });

    if (tabs.length === 0) {
      setLog('❌ Вкладка mangabuff.ru не найдена!\nОткройте сайт и войдите в аккаунт.');
      return;
    }

    const tab = tabs[0];
    setLog(`Найдена вкладка: ${tab.url}\nИнжектируем content.js...`);

    await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      files: ['content.js'],
    });

    setLog('✅ Скрипт запущен. Данные будут отправлены через секунду.');
    setTimeout(checkStatus, 1500);

  } catch (e) {
    setLog(`Ошибка: ${e.message}`);
  } finally {
    sendBtn.disabled = false;
    sendBtn.textContent = '📤 Отправить сессию сейчас';
  }
});

// ---------------------------------------------------------------------------
// Кнопка: открыть/переключить вкладку
// ---------------------------------------------------------------------------

refreshBtn.addEventListener('click', async () => {
  const tabs = await chrome.tabs.query({ url: 'https://mangabuff.ru/*' });

  if (tabs.length > 0) {
    await chrome.tabs.update(tabs[0].id, { active: true });
    const win = await chrome.windows.get(tabs[0].windowId);
    await chrome.windows.update(win.id, { focused: true });
    setLog('Переключились на вкладку MangaBuff.');
  } else {
    await chrome.tabs.create({ url: 'https://mangabuff.ru' });
    setLog('Открыта новая вкладка MangaBuff.');
  }
});

// ---------------------------------------------------------------------------
// Init
// ---------------------------------------------------------------------------

checkStatus();
setInterval(checkStatus, 5000);