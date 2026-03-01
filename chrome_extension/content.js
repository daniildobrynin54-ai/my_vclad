/**
 * MangaBuff Session Bridge — Content Script
 *
 * Делает POST к localhost прямо из контекста страницы.
 */

(function () {
  'use strict';

  if (window.location.pathname === '/login') return;

  const BRIDGE_URL = 'http://localhost:8765';

  function getCsrf() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    if (meta && meta.content) return meta.content.trim();
    const input = document.querySelector('input[name="_token"]');
    if (input && input.value) return input.value.trim();
    return '';
  }

  async function sendSession() {
    // Запрашиваем cookies у background.js (он использует url: вместо domain:)
    let cookies = [];
    try {
      const resp = await chrome.runtime.sendMessage({ type: 'GET_COOKIES' });
      cookies = resp?.cookies || [];
    } catch (e) {
      console.error('[Bridge] sendMessage GET_COOKIES failed:', e);
      return;
    }

    console.log('[Bridge] Получено cookies:', cookies.length,
      '| mangabuff_session:', cookies.some(c => c.name === 'mangabuff_session') ? 'ДА' : 'НЕТ');

    // Если сессии нет — ждём 1 секунду и пробуем ещё раз (страница могла только что загрузиться)
    if (!cookies.some(c => c.name === 'mangabuff_session')) {
      console.warn('[Bridge] mangabuff_session не найден, повтор через 1 сек...');
      setTimeout(sendSession, 1000);
      return;
    }

    const payload = {
      csrf_token:  getCsrf(),
      user_agent:  navigator.userAgent,
      page_url:    window.location.href,
      timestamp:   Date.now(),
      all_cookies: cookies.map(c => ({
        name:   c.name,
        value:  c.value,
        domain: c.domain,
        path:   c.path,
        secure: c.secure,
      })),
    };

    try {
      const r = await fetch(BRIDGE_URL + '/update_session', {
        method:  'POST',
        headers: { 'Content-Type': 'application/json' },
        body:    JSON.stringify(payload),
      });
      const ok = r.ok;
      console.log(ok
        ? '[Bridge] ✅ Сессия передана Python (csrf: ' + (payload.csrf_token ? 'есть' : 'нет') + ', cookies: ' + cookies.length + ')'
        : '[Bridge] ❌ HTTP ' + r.status
      );
      try { chrome.runtime.sendMessage({ type: 'SESSION_SENT', ok }); } catch(_) {}
    } catch (e) {
      console.log('[Bridge] Python недоступен:', e.message);
      try { chrome.runtime.sendMessage({ type: 'SESSION_SENT', ok: false }); } catch(_) {}
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', sendSession);
  } else {
    sendSession();
  }

})();