/*
 * History page: who said each request, how sure voice ID was, which device
 * heard it, and the reply. Talks to libreecho/history/* over Home
 * Assistant's websocket, like the Voices page.
 */
(function () {
  'use strict';
  const $ = s => document.querySelector(s);
  const hass = () => (window.frameElement && window.frameElement.hass) || null;
  const LABEL = { known: 'Known', probably: 'Probably', unknown: 'Unknown', guest: 'Guest' };
  let people = null;

  function el(tag, props, children) {
    const node = document.createElement(tag);
    Object.assign(node, props || {});
    for (const child of [].concat(children || [])) node.append(child);
    return node;
  }

  async function ws(msg) {
    $('#h-error').textContent = '';
    try {
      return await hass().callWS(msg);
    } catch (e) {
      $('#h-error').textContent = (e && e.message) || 'Home Assistant refused the request';
      throw e;
    }
  }

  function when(iso) {
    return new Date(iso).toLocaleString(undefined, { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
  }

  function who(h) {
    if (h.confidence === 'guest') return h.name ? h.name + ' (guest)' : 'A guest';
    return h.name || 'Someone';
  }

  async function load() {
    const msg = { type: 'libreecho/history/list' };
    if ($('#h-person').value) msg.person_id = $('#h-person').value;
    if ($('#h-confidence').value) msg.confidence = $('#h-confidence').value;
    const data = await ws(msg);
    if (!people) {
      people = data.people;
      for (const p of people) $('#h-person').append(el('option', { value: p.id, textContent: p.name }));
    }
    $('#h-note').hidden = data.voice_id;
    const list = $('#h-list');
    list.textContent = '';
    if (!data.history.length) list.append(el('p', { className: 'h-empty', textContent: 'Nothing yet.' }));
    for (const h of data.history) {
      const tags = [el('span', { className: 'h-tag ' + h.confidence, textContent: LABEL[h.confidence] || h.confidence })];
      if (h.claimed) tags.push(el('span', { className: 'h-tag', textContent: 'said so' }));
      if (h.follow_up) tags.push(el('span', { className: 'h-tag', textContent: 'follow-up' }));
      list.append(el('div', { className: 'h-row' }, [
        el('div', { className: 'h-head' }, [el('strong', { textContent: who(h) })].concat(tags, [
          el('span', { className: 'h-meta', textContent: [when(h.when), h.area || h.device_name].filter(Boolean).join(' · ') })
        ])),
        el('p', { className: 'h-said', textContent: '"' + h.text + '"' }),
        h.reply ? el('p', { className: 'h-reply', textContent: h.reply }) : ''
      ]));
    }
    $('#h-card').hidden = false;
  }

  function start() {
    if (!window.frameElement || !hass()) { $('#h-signin').hidden = false; return; }
    $('#h-person').onchange = () => load();
    $('#h-confidence').onchange = () => load();
    $('#h-clear').onclick = async () => {
      if (!confirm('Delete all history?')) return;
      await ws({ type: 'libreecho/history/clear' });
      load();
    };
    load().catch(() => {});
    setInterval(() => { if (!document.hidden && document.activeElement === document.body) load().catch(() => {}); }, 15000);
  }

  start();
})();
