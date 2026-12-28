(() => {
  'use strict';
  if (document.getElementById('hyperc-feedback')) return;
  const script = document.currentScript;
  const asset = name => new URL(name, script.src).href;
  const endpoint = new URL(script.dataset.feedbackEndpoint || '/hub/v1/feedback', location.href).href;
  const source = script.dataset.feedbackSource || 'website';
  const host = document.createElement('div');
  host.id = 'hyperc-feedback';
  host.setAttribute('data-html2canvas-ignore', '');
  const root = host.attachShadow({mode: 'open'});
  root.innerHTML = `
    <link rel="stylesheet" href="${asset('feedback.css')}">
    <button class="bubble" type="button" aria-haspopup="dialog" aria-controls="feedback-dialog" aria-expanded="false" title="Send feedback. Drag to move, or use the arrow keys.">
      <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M21 11.5a8.5 8.5 0 0 1-8.5 8.5H4l-3 3V11.5A8.5 8.5 0 0 1 9.5 3h3a8.5 8.5 0 0 1 8.5 8.5Z" transform="translate(1 -1) scale(.9)"/><path d="M7 10h10M7 14h6"/></svg>
      <span>Send feedback</span>
    </button>
    <dialog id="feedback-dialog" aria-labelledby="feedback-title">
      <form>
        <header><div><h2 id="feedback-title">Send feedback</h2><p>Help us make HyperC better.</p></div><button class="close" type="button" aria-label="Close feedback">×</button></header>
        <label for="feedback-message">What would you like us to know?</label>
        <textarea id="feedback-message" name="message" rows="4" maxlength="10000" required placeholder="Tell us what happened or share an idea…"></textarea>
        <label for="feedback-email">Your email</label>
        <input id="feedback-email" name="email" type="email" autocomplete="email" maxlength="254" required placeholder="you@example.com">
        <label class="check"><input name="include" type="checkbox" checked> Include a screenshot of this page</label>
        <p class="hint">Review the screenshot before sending. Form values and private areas are hidden.</p>
        <div class="capture" aria-live="polite"><p class="capture-status">Preparing screenshot…</p><button class="preview-link" type="button" aria-label="Expand page screenshot" aria-expanded="false" hidden><img alt="Page screenshot to include with your feedback"></button><button class="retake" type="button">Retake screenshot</button></div>
        <p class="status" role="status" aria-live="polite"></p>
        <footer><span>Sent to the HyperC team</span><button class="send" type="submit">Send feedback</button></footer>
      </form>
      <div class="thanks" hidden><button class="close" type="button" aria-label="Close feedback">×</button><div class="tick" aria-hidden="true">✓</div><h2>Thanks for your feedback</h2><p>We received your message<span class="received-image"></span>.</p><p class="reference"></p><button class="done" type="button">Done</button></div>
    </dialog>`;
  document.body.append(host);
  const $ = s => root.querySelector(s);
  const bubble = $('.bubble'), dialog = $('dialog'), form = $('form');
  const status = $('.status'), include = form.elements.include, send = $('.send');
  let picture = null, capturing = false, sending = false, captureId = 0, renderer;
  let dragged = false, drag = null, returnFocus;
  let lastTouchAt = -Infinity;
  const positionKey = 'hyperc.feedback.position.v1';
  const safeUrl = value => {
    const u = new URL(value);
    return u.origin + u.pathname.replace(/\/s\/[^/]+\//g, '/s/[workspace]/') +
      (u.hash.startsWith('#/') ? u.hash.split('?')[0] : '');
  };
  const context = () => ({url: safeUrl(location.href), title: document.title.slice(0, 300),
    viewport: `${innerWidth}×${innerHeight}`, source});
  let pageContext;
  function place(x, y, save = false) {
    const left = Math.max(8, Math.min(x, innerWidth - bubble.offsetWidth - 8));
    const top = Math.max(8, Math.min(y, innerHeight - bubble.offsetHeight - 8));
    bubble.style.left = `${left}px`; bubble.style.top = `${top}px`;
    bubble.style.right = 'auto'; bubble.style.bottom = 'auto';
    if (save) {
      try { localStorage.setItem(positionKey, JSON.stringify({x: left / innerWidth, y: top / innerHeight})); } catch (_) {}
    }
  }
  const css = root.querySelector('link');
  css.addEventListener('load', () => {
    try {
      const p = JSON.parse(localStorage.getItem(positionKey));
      if (p && Number.isFinite(p.x) && Number.isFinite(p.y)) place(p.x * innerWidth, p.y * innerHeight);
    } catch (_) {}
  });
  bubble.addEventListener('pointerdown', e => {
    if (e.button !== 0 || !e.isPrimary) return;
    const r = bubble.getBoundingClientRect();
    drag = {id: e.pointerId, x: e.clientX, y: e.clientY, left: r.left, top: r.top};
    dragged = false; bubble.setPointerCapture(e.pointerId);
  });
  bubble.addEventListener('pointermove', e => {
    if (!drag || e.pointerId !== drag.id) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (Math.hypot(dx, dy) > 5) dragged = true;
    if (dragged) { bubble.classList.add('dragging'); place(drag.left + dx, drag.top + dy); }
  });
  function endDrag(e) {
    if (!drag || e.pointerId !== drag.id) return;
    if (dragged) { const r = bubble.getBoundingClientRect(); place(r.left, r.top, true); }
    const tapped = !dragged && e.type === 'pointerup' && e.pointerType === 'touch';
    if (e.type === 'pointerup' && e.pointerType === 'touch') lastTouchAt = performance.now();
    drag = null; bubble.classList.remove('dragging');
    if (tapped) openFeedback();
  }
  bubble.addEventListener('pointerup', endDrag);
  bubble.addEventListener('pointercancel', e => { endDrag(e); dragged = false; });
  bubble.addEventListener('lostpointercapture', endDrag);
  bubble.addEventListener('keydown', e => {
    const moves = {ArrowLeft: [-16, 0], ArrowRight: [16, 0], ArrowUp: [0, -16], ArrowDown: [0, 16]};
    if (!moves[e.key]) return;
    e.preventDefault(); const r = bubble.getBoundingClientRect(), [dx, dy] = moves[e.key];
    place(r.left + dx, r.top + dy, true);
  });
  window.addEventListener('resize', () => {
    if (bubble.style.left) { const r = bubble.getBoundingClientRect(); place(r.left, r.top); }
  });
  function loadRenderer() {
    if (window.html2canvas) return Promise.resolve(window.html2canvas);
    if (!renderer) renderer = new Promise((resolve, reject) => {
      const s = document.createElement('script'); s.src = asset('html2canvas.min.js');
      s.onload = () => resolve(window.html2canvas);
      s.onerror = () => { renderer = null; s.remove(); reject(new Error('Screenshot capture could not load.')); };
      document.head.append(s);
    });
    return renderer;
  }
  function privateClone(doc) {
    doc.querySelectorAll('input,textarea,select').forEach(el => {
      el.value = ''; el.removeAttribute('value'); el.removeAttribute('placeholder');
      if (el.tagName === 'TEXTAREA') el.textContent = '';
      if (el.tagName === 'SELECT') el.replaceChildren();
      if ('checked' in el) { el.checked = false; el.removeAttribute('checked'); }
    });
    doc.querySelectorAll('[data-feedback-private],[data-private],[data-secret],iframe,video').forEach(el => {
      el.style.visibility = 'hidden';
    });
    const nodes = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT);
    let n;
    while ((n = nodes.nextNode())) {
      if (['SCRIPT', 'STYLE', 'NOSCRIPT'].includes(n.parentElement?.tagName)) continue;
      n.textContent = n.textContent.replace(/\b(?:test|profit|free|sk)-[A-Za-z0-9_-]{8,}\b/g, '[hidden]')
        .replace(/\/s\/[A-Za-z0-9_-]{16,}\//g, '/s/[hidden]/')
        .replace(/\b(Bearer\s+)[A-Za-z0-9._-]+/gi, '$1[hidden]')
        .replace(/([?&](?:token|key|k|access_token|api_key|invite|code)=)[^\s&#]+/gi, '$1[hidden]');
    }
  }
  function ready() { send.disabled = sending || (include.checked && (capturing || !picture)); }
  async function capture() {
    const id = ++captureId;
    picture = null; capturing = true;
    $('.retake').disabled = true;
    $('.preview-link').hidden = true;
    $('.capture-status').textContent = 'Preparing screenshot…'; ready();
    pageContext = context();
    try {
      const render = await loadRenderer();
      const canvas = await render(document.documentElement, {
        logging: false, useCORS: true, allowTaint: false, imageTimeout: 4000,
        width: innerWidth, height: innerHeight, x: scrollX, y: scrollY,
        scrollX, scrollY, scale: Math.min(1, 1600 / innerWidth, Math.sqrt(2000000 / (innerWidth * innerHeight))),
        backgroundColor: '#ffffff', onclone: privateClone,
        ignoreElements: el => el.id === 'hyperc-feedback' || el.hasAttribute('data-html2canvas-ignore') ||
          el.matches('iframe,video,[data-feedback-private],[data-private],[data-secret]')
      });
      if (id !== captureId) return;
      let data = canvas.toDataURL('image/jpeg', .8);
      if (data.length > 1350000) data = canvas.toDataURL('image/jpeg', .55);
      if (data.length > 1400000) throw new Error('This screenshot is too large.');
      picture = data; $('.preview-link img').src = data;
      $('.preview-link').hidden = false;
      $('.capture-status').textContent = 'Screenshot ready — review below.';
    } catch (_) {
      if (id === captureId) $('.capture-status').textContent = 'Screenshot unavailable. Retry, or uncheck the screenshot option to send your message.';
    } finally {
      if (id === captureId) { capturing = false; $('.retake').disabled = false; ready(); }
    }
  }
  function openFeedback() {
    if (dialog.open) return;
    returnFocus = root.activeElement || document.activeElement;
    bubble.setAttribute('aria-expanded', 'true');
    dialog.showModal(); form.elements.message.focus();
    if (!sending && !form.hidden) {
      pageContext = context();
      if (include.checked) capture();
    }
  }
  bubble.addEventListener('click', e => {
    if (e.pointerType === 'touch' || (e.detail > 0 && performance.now() - lastTouchAt < 600)) return;
    if (dragged && e.detail !== 0) { dragged = false; return; }
    openFeedback();
  });
  function close() { dialog.close(); (returnFocus || bubble).focus(); }
  root.querySelectorAll('.close,.done').forEach(b => b.addEventListener('click', close));
  dialog.addEventListener('click', e => { if (e.target === dialog) {
    const r = dialog.getBoundingClientRect();
    if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) close();
  }});
  dialog.addEventListener('cancel', () => { if (sending) status.textContent = 'Sending continues in the background.'; });
  $('.retake').addEventListener('click', capture);
  $('.preview-link').addEventListener('click', () => {
    const expanded = $('.preview-link').classList.toggle('expanded');
    $('.preview-link').setAttribute('aria-expanded', String(expanded));
  });
  include.addEventListener('change', () => {
    $('.capture').hidden = !include.checked;
    if (include.checked && !picture && !capturing) capture();
    ready();
  });
  form.addEventListener('submit', async e => {
    e.preventDefault(); if (sending || send.disabled || !form.reportValidity()) return;
    if (!form.elements.message.value.trim()) { status.textContent = 'Please enter your feedback.'; return; }
    sending = true; ready(); send.textContent = 'Sending…'; status.textContent = '';
    const attached = include.checked;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 30000);
    try {
      const response = await fetch(endpoint, {method: 'POST', credentials: 'omit',
        headers: {'Content-Type': 'application/json', ...(source === 'builder' ? {'X-HCB-UI': '1'} : {})},
        body: JSON.stringify({message: form.elements.message.value.trim(), email: form.elements.email.value.trim(),
          page: pageContext || context(), screenshot: attached ? picture : null}), signal: controller.signal});
      const result = await response.json().catch(() => ({}));
      if (!response.ok || !result.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Feedback could not be sent. Please try again.');
      $('.received-image').textContent = attached ? ' and screenshot' : '';
      $('.reference').textContent = `Reference: ${result.id}`;
      form.hidden = true; $('.thanks').hidden = false; $('.done').focus();
      picture = null; $('.preview-link img').removeAttribute('src');
    } catch (error) {
      status.textContent = error.name === 'AbortError' ? 'The request timed out. Please try again.' :
        (error instanceof TypeError ? 'Could not connect. Your feedback is still here — please try again.' : error.message);
    } finally { clearTimeout(timer); sending = false; send.textContent = 'Send feedback'; ready(); }
  });
  dialog.addEventListener('close', () => {
    bubble.setAttribute('aria-expanded', 'false');
    if (!form.hidden) return;
    form.reset(); form.hidden = false; $('.thanks').hidden = true; status.textContent = '';
    $('.capture').hidden = false; pageContext = null; captureId++; capturing = false; ready();
  });
})();
