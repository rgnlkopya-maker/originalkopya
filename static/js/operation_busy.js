(() => {
  'use strict';
  if (window.OperationBusy) return;
  const css = document.createElement('style');
  css.textContent = '.operation-busy{opacity:.68!important;cursor:wait!important}.operation-wheel{display:inline-block;width:.9em;height:.9em;margin-inline-end:.45em;border:.13em solid currentColor;border-inline-end-color:transparent;border-radius:50%;vertical-align:-.05em;will-change:transform;animation:operation-rotate .8s linear infinite!important}@keyframes operation-rotate{from{transform:rotate(0deg)}to{transform:rotate(360deg)}}@media(prefers-reduced-motion:reduce){.operation-wheel{animation-duration:2.4s!important}}';
  document.head.appendChild(css);
  const nativeForms = new WeakSet();
  const restoreOnPageShow = new Set();

  function key() {
    if (window.crypto.randomUUID) return window.crypto.randomUUID();
    const value = window.crypto.getRandomValues(new Uint8Array(16));
    value[6] = (value[6] & 15) | 64;
    value[8] = (value[8] & 63) | 128;
    return Array.from(value, byte => byte.toString(16).padStart(2, '0'))
      .join('').replace(/^(........)(....)(....)(....)(............)$/, '$1-$2-$3-$4-$5');
  }

  function start(button, label) {
    if (!button) return () => {};
    const children = Array.from(button.childNodes);
    const oldBusy = button.getAttribute('aria-busy');
    const oldDisabled = button.disabled;
    const wheel = document.createElement('span');
    wheel.className = 'operation-wheel';
    wheel.setAttribute('aria-hidden', 'true');
    const status = document.createElement('span');
    status.setAttribute('role', 'status');
    status.textContent = label;
    button.replaceChildren(wheel, status);
    button.classList.add('operation-busy');
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
    let restored = false;
    return () => {
      if (restored) return;
      restored = true;
      button.replaceChildren(...children);
      button.classList.remove('operation-busy');
      button.disabled = oldDisabled;
      if (oldBusy === null) button.removeAttribute('aria-busy');
      else button.setAttribute('aria-busy', oldBusy);
    };
  }

  function bindForm(form, { label = 'Kaydediliyor…', uploadLabel = '' } = {}) {
    if (!form || nativeForms.has(form)) return;
    nativeForms.add(form);
    let inFlight = false;
    form.addEventListener('submit', event => {
      if (event.defaultPrevented) return;
      if (inFlight) { event.preventDefault(); return; }
      const button = event.submitter || form.querySelector('button[type="submit"],button:not([type])');
      let input = form.querySelector('input[name="_operation_id"]');
      if (!input) {
        input = document.createElement('input');
        input.type = 'hidden';
        input.name = '_operation_id';
        form.appendChild(input);
      }
      if (!input.value) input.value = key();
      // Native successful submitter name/value must still reach the server.
      let submitterInput;
      if (button?.name) {
        submitterInput = document.createElement('input');
        submitterInput.type = 'hidden';
        submitterInput.name = button.name;
        submitterInput.value = button.value;
        form.appendChild(submitterInput);
      }
      inFlight = true;
      const hasFiles = uploadLabel && Array.from(form.elements).some(field=>field.type==='file' && field.files?.length);
      const stop = start(button, hasFiles ? uploadLabel : label);
      const clear = () => {
        inFlight = false;
        stop();
        submitterInput?.remove();
        restoreOnPageShow.delete(clear);
      };
      restoreOnPageShow.add(clear);
    });
    // A separate order starts on a fresh form. Keep this form's key on Back/retry.

  }

  window.addEventListener('pageshow', () => {
    for (const restore of restoreOnPageShow) restore();
  });
  window.OperationBusy = { key, start, bindForm };
})();
