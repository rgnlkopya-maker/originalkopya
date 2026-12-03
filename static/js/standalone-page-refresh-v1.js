(() => {
  'use strict';
  if (navigator.standalone !== true && !window.matchMedia('(display-mode: standalone)').matches) return;
  const button = document.getElementById('standalonePageRefresh');
  const hint = document.getElementById('standalonePageRefreshHint');
  if (!button || !hint) return;
  button.hidden = false;
  const editField = 'input:not([type="search"]):not([type="hidden"]):not([type="button"]):not([type="submit"]),textarea,select,[contenteditable="true"]';
  let edited = false;
  const noteEdit = (event) => {
    if (!event.isTrusted || !event.target.matches?.(editField)) return;
    const form = event.target.closest('form');
    if (form?.getAttribute('method')?.toLowerCase() === 'get' || event.target.closest('#filterPanel,[role="search"]')) return;
    edited = true;
  };
  document.addEventListener('input', noteEdit, true);
  document.addEventListener('change', noteEdit, true);
  let timer;
  const message = (text, ms = 0) => {
    clearTimeout(timer);
    hint.textContent = text;
    hint.hidden = !text;
    if (ms) timer = setTimeout(() => { hint.hidden = true; }, ms);
  };
  let reloading = false;
  const refresh = () => {
    if (reloading) return;
    if (navigator.onLine === false) return message('İnternet bağlantısı yok.', 2600);
    if (edited && !window.confirm('Sayfayı yenilersen kaydedilmemiş değişiklikleri kaybedebilirsin. Yenilensin mi?')) {
      message('');
      return;
    }
    reloading = true;
    button.disabled = true;
    message('Sayfa yenileniyor…');
    window.location.reload();
  };
  button.addEventListener('click', refresh);
  window.addEventListener('pageshow', (event) => {
    if (!event.persisted) return;
    reloading = false;
    button.disabled = false;
    message('');
  });
  const rootAtTop = () => Math.max(window.scrollY, document.scrollingElement?.scrollTop || 0) <= 1;
  const modalOpen = () => !!document.querySelector('.modal.show,dialog[open],[aria-modal="true"]:not([hidden])') &&
    [...document.querySelectorAll('.modal.show,dialog[open],[aria-modal="true"]:not([hidden])')].some(e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden');
  const blocked = 'a,button,summary,input,label,textarea,select,form,[contenteditable],iframe,[role="dialog"],[data-no-pull-refresh]';
  const nestedScroll = (element) => {
    for (let e = element; e && e !== document.body && e !== document.documentElement; e = e.parentElement) {
      if (e.scrollHeight > e.clientHeight + 2 && /auto|scroll|overlay/.test(getComputedStyle(e).overflowY)) return true;
    }
    return false;
  };
  const trigger = 75;
  let gesture = null;
  const cancel = () => {
    if (gesture?.captured) message('');
    gesture = null;
  };
  document.addEventListener('touchstart', (event) => {
    cancel();
    if (event.touches.length !== 1 || !rootAtTop() || modalOpen() || edited || reloading ||
        event.target.closest?.(blocked) || nestedScroll(event.target)) return;
    const touch = event.touches[0];
    gesture = { id: touch.identifier, x: touch.clientX, y: touch.clientY, distance: 0, captured: false };
  }, { passive: true });
  document.addEventListener('touchmove', (event) => {
    if (!gesture) return;
    if (event.touches.length !== 1 || !rootAtTop()) return cancel();
    const touch = event.touches[0];
    if (touch.identifier !== gesture.id) return cancel();
    const dx = Math.abs(touch.clientX - gesture.x);
    const dy = touch.clientY - gesture.y;
    if (!gesture.captured && (dy < -7 || dx > Math.max(12, dy))) return cancel();
    if (!gesture.captured && dy < 9) return;
    gesture.captured = true;
    gesture.distance = dy;
    if (event.cancelable) event.preventDefault();
    const text = dy >= trigger ? 'Bırak, yenilensin' : 'Yenilemek için aşağı çek';
    if (hint.hidden || hint.textContent !== text) message(text);
  }, { passive: false });
  document.addEventListener('touchend', (event) => {
    if (!gesture || ![...event.changedTouches].some(t => t.identifier === gesture.id)) return;
    const ready = gesture.captured && gesture.distance >= trigger && rootAtTop();
    cancel();
    if (ready) refresh();
  }, { passive: true });
  document.addEventListener('touchcancel', cancel, { passive: true });
})();
