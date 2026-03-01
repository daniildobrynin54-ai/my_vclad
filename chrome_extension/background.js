/**
 * MangaBuff Session Bridge — Background Service Worker
 */

const BRIDGE_URL     = 'http://localhost:8765';
const POLL_INTERVAL  = 3000;
const MANGABUFF_URL  = 'https://mangabuff.ru';

// ---------------------------------------------------------------------------
// Запросы от content.js
// ---------------------------------------------------------------------------

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {

  // content.js просит cookies — используем URL (не domain!) для надёжного матчинга
  if (msg.type === 'GET_COOKIES') {
    chrome.cookies.getAll({ url: MANGABUFF_URL })
      .then(cookies => {
        console.log('[Bridge] Всего cookies для mangabuff.ru:', cookies.length);
        console.log('[Bridge] Имена:', cookies.map(c => c.name).join(', '));
        sendResponse({ cookies });
      })
      .catch(e => {
        console.error('[Bridge] Ошибка getAll:', e);
        sendResponse({ cookies: [] });
      });
    return true;
  }

  if (msg.type === 'SESSION_SENT') {
    setBadge(msg.ok ? '✓' : '?', msg.ok ? '#28a745' : '#fd7e14');
    return false;
  }

});

// ---------------------------------------------------------------------------
// Периодический опрос: обновить страницу?
// ---------------------------------------------------------------------------

async function checkRefresh() {
  try {
    const resp = await fetch(BRIDGE_URL + '/check_refresh');
    if (!resp.ok) return;
    const data = await resp.json();
    if (!data.refresh_needed) return;

    const tabs = await chrome.tabs.query({ url: 'https://mangabuff.ru/*' });
    if (!tabs.length) { setBadge('!', '#dc3545'); return; }

    setBadge('↺', '#fd7e14');
    await chrome.tabs.reload(tabs[0].id, { bypassCache: true });
  } catch (_) {}
}

setInterval(checkRefresh, POLL_INTERVAL);

// ---------------------------------------------------------------------------
// Инжектируем content.js при загрузке вкладки
// ---------------------------------------------------------------------------

chrome.tabs.onUpdated.addListener(async (tabId, changeInfo, tab) => {
  if (changeInfo.status !== 'complete' || !tab.url?.includes('mangabuff.ru')) return;
  try {
    await chrome.scripting.executeScript({ target: { tabId }, files: ['content.js'] });
  } catch (_) {}
});

// ---------------------------------------------------------------------------

function setBadge(text, color) {
  chrome.action.setBadgeText({ text });
  chrome.action.setBadgeBackgroundColor({ color });
}

setBadge('…', '#6c757d');
console.log('[Bridge] Service worker запущен');