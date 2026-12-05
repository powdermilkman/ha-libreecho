/*
 * Memories page: what the assistant remembers, who it is about, and when it
 * expires. Add or delete over libreecho/memories/* on Home Assistant's
 * websocket, like the other LibreEcho pages.
 */
(function () {
  'use strict';
  const $ = s => document.querySelector(s);
  const hass = () => (window.frameElement && window.frameElement.hass) || null;
  const SOURCE = { said: 'asked to remember', auto: 'picked up', page: 'added here' };
  let people = null;

  function el(tag, props, children) {
    const node = document.createElement(tag);
    Object.assign(node, props || {});
    for (const child of [].concat(children || [])) node.append(child);
    return node;
  }

  async function ws(msg) {
    $('#m-error').textContent = '';
    try {
      return await hass().callWS(msg);
    } catch (e) {
      $('#m-error').textContent = (e && e.message) || 'Home Assistant refused the request';
      throw e;
    }
  }

  function day(iso) {
    return new Date(iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
  }

  async function load() {
    const data = await ws({ type: 'libreecho/memories/list' });
    $('#m-off').hidden = data.on;
    $('#m-card').hidden = !data.on;
    if (!data.on) return;
    if (!people) {
      people = data.people;
      for (const p of people) $('#m-person').append(el('option', { value: p.id, textContent: p.name }));
    }
    const list = $('#m-list');
    list.textContent = '';
    if (!data.memories.length) list.append(el('p', { className: 'm-empty', textContent: 'Nothing yet. Say "remember that..." to an Echo.' }));
    for (const m of data.memories) {
      const meta = [m.person || 'The household', SOURCE[m.source] || m.source, day(m.created)];
      if (m.expires) meta.push('until ' + day(m.expires));
      list.append(el('div', { className: 'm-row' }, [
        el('div', { className: 'm-body' }, [
          el('span', { textContent: m.text }),
          el('span', { className: 'm-meta', textContent: meta.join(' · ') })
        ]),
        el('button', {
          className: 'm-btn bad', type: 'button', textContent: 'Forget',
          onclick: async () => { await ws({ type: 'libreecho/memories/delete', memory_id: m.id }); load(); }
        })
      ]));
    }
  }

  function start() {
    if (!window.frameElement || !hass()) { $('#m-signin').hidden = false; return; }
    $('#m-form').onsubmit = async e => {
      e.preventDefault();
      const text = $('#m-text').value.trim();
      if (!text) return;
      await ws({ type: 'libreecho/memories/add', text, person_id: $('#m-person').value || null });
      $('#m-text').value = '';
      load();
    };
    load().catch(() => {});
  }

  start();
})();
