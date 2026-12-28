(() => {
  'use strict';
  if (window.__hypercCommandLoader) return;
  window.__hypercCommandLoader = true;
  const root = new URL('./', document.baseURI);
  const api = new URL('api/achievements', root);
  const base = `${api.href}/`, nativeFetch = window.fetch;
  const background = headers => { const out = new Headers(headers); if (!out.has('X-HCB-Active')) out.set('X-HCB-Active', '0'); return out; };
  window.fetch = function (input, init) {
    let url = '';
    try { url = new URL(input instanceof Request ? input.url : String(input), document.baseURI).href; } catch (_) {  }
    if (!url.startsWith(base)) return nativeFetch.apply(this, arguments);
    if (input instanceof Request && !(init && init.headers)) return nativeFetch.call(this, new Request(input, { headers: background(input.headers) }), init);
    return nativeFetch.call(this, input, { ...init, headers: background(init && init.headers) });
  };
  const stop = new AbortController();
  const timer = setTimeout(() => stop.abort(), 2500);
  fetch(`${api.href}/bootstrap`, {
    credentials: 'same-origin', cache: 'no-store', signal: stop.signal,
    headers: { 'X-HCB-UI': '1', 'X-HCB-Client': 'app', 'X-HCB-Active': '0' }
  }).then(async response => {
    if (!response.ok) return;
    const config = await response.json();
    if (!config || config.enabled !== true) return;
    const assets = new URL(config.asset_base || '/hub/web/achievements', location.origin);
    if (assets.origin !== location.origin || !assets.pathname.startsWith('/hub/web/achievements')) return;
    const tag = document.createElement('script');
    tag.src = `${assets.href.replace(/\/$/, '')}/command.js`;
    tag.dataset.surface = 'builder';
    tag.dataset.apiBase = api.href;
    tag.dataset.assetBase = assets.href.replace(/\/$/, '');
    tag.dataset.galleryUrl = config.gallery_url || '/hub/achievements';
    tag.defer = true;
    tag.onerror = () => tag.remove();
    document.head.append(tag);
  }).catch(() => {}).finally(() => clearTimeout(timer));
})();
