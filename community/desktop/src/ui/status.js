'use strict';
// Draws what the main process says (words.js composes it). Only text is ever set, never markup: the log's lines come
// from programs.

(() => {
  const $ = (id) => document.getElementById(id);
  let shown = '';
  let said = '';

  function draw(page) {
    document.body.className = page.busy ? 'busy' : '';
    $('title').textContent = page.title;
    $('text').textContent = page.text;
    // Read aloud when it says something new, not at every second that it counts down.
    const words = `${page.title}. ${page.text}`;
    if (words.replace(/\d+/g, '') !== said) {
      said = words.replace(/\d+/g, '');
      $('said').textContent = words;
    }
    $('bar').hidden = page.progress === null;
    if (page.progress !== null) $('bar').value = Math.round(page.progress * 100);

    // The buttons are made again only when they change: a press must not be lost to a redraw.
    const key = JSON.stringify(page.actions);
    if (key !== shown) {
      shown = key;
      $('actions').replaceChildren(
        ...page.actions.map((action) => {
          const button = document.createElement('button');
          button.textContent = action.label;
          button.className = action.primary ? 'primary' : '';
          button.dataset.id = action.id;
          button.addEventListener('click', () => {
            if (action.id !== 'logs' && action.id !== 'page') button.disabled = true;
            window.hcbUi.act(action.id);
          });
          return button;
        }),
      );
    }

    const text = page.log.join('\n');
    if ($('log').textContent !== text) {
      $('log').textContent = text;
      $('log').scrollTop = $('log').scrollHeight;
    }
    if (page.log.length && $('lines').hidden) $('lines').open = true;
    $('lines').hidden = !page.log.length;
  }

  window.hcbUi.onPage(draw);
})();
