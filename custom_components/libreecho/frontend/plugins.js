/*
 * Plugins page: installed plugins (on/off, tools, per-person settings), the
 * model for each kind of work, and the voice devices with what they can do.
 * Talks to libreecho/plugins/* over Home Assistant's websocket.
 */
(function () {
  'use strict';
  const $ = s => document.querySelector(s);
  const hass = () => (window.frameElement && window.frameElement.hass) || null;
  const ROLE = { voice: 'Voice requests', research: 'Research', background: 'Background work', vision: 'Looking at pictures' };
  const CAN = { speak: 'speak', sound: 'Echo sounds', sound_url: 'play audio', glow: 'glow', sleep_timer: 'sleep timer', whisper: 'whisper' };

  function el(tag, props, children) {
    const node = document.createElement(tag);
    Object.assign(node, props || {});
    for (const child of [].concat(children || [])) node.append(child);
    return node;
  }

  async function ws(msg) {
    $('#p-error').textContent = '';
    try { return await hass().callWS(msg); } catch (e) {
      $('#p-error').textContent = (e && e.message) || 'Home Assistant refused the request';
      throw e;
    }
  }

  function entityName(id) {
    const s = hass().states[id];
    return (s && s.attributes.friendly_name) || id;
  }

  function fieldInput(plugin, person, f) {
    const value = (plugin.settings[person.id] || {})[f.key];
    const save = v => ws({ type: 'libreecho/plugins/person_setting', key: plugin.key, person_id: person.id, field: f.key, value: v });
    let input;
    if (f.kind === 'boolean') {
      input = el('input', { type: 'checkbox', checked: !!value });
      input.onchange = () => save(input.checked);
    } else if (f.kind === 'select' || f.kind === 'entity') {
      input = el('select');
      input.append(el('option', { value: '', textContent: 'Not set' }));
      const options = f.kind === 'select' ? f.options.map(o => [o, o])
        : Object.keys(hass().states).filter(id => id.startsWith(f.domain + '.')).sort().map(id => [id, entityName(id)]);
      for (const [v, label] of options) input.append(el('option', { value: v, textContent: label, selected: v === value }));
      input.onchange = () => save(input.value || null);
    } else {
      input = el('input', { type: 'text', value: value || '', maxLength: 500 });
      input.onchange = () => save(input.value.trim() || null);
    }
    input.setAttribute('aria-label', f.label + ' for ' + person.name);
    return input;
  }

  function render(data) {
    $('#p-api').textContent = data.api.version + ' (' + data.api.status + ')';
    const list = $('#p-list');
    list.textContent = '';
    if (!data.plugins.length) list.append(el('p', { className: 'p-empty', textContent: 'No plugins yet.' }));
    for (const p of data.plugins) {
      const toggle = el('input', { type: 'checkbox', checked: p.enabled });
      toggle.onchange = async () => { await ws({ type: 'libreecho/plugins/enable', key: p.key, enabled: toggle.checked }); load(); };
      const row = el('div', { className: 'p-row' }, [
        el('div', { className: 'p-head' }, [
          el('label', { className: 'room-check' }, [toggle, ' ', el('strong', { textContent: p.name })]),
          el('span', { className: 'p-tag', textContent: p.builtin ? 'built in' : 'add-on' }),
          el('span', { className: 'p-meta', textContent: 'version ' + p.version })
        ]),
        p.description ? el('p', { className: 'p-meta', textContent: p.description }) : '',
        p.error ? el('p', { className: 'p-error', textContent: p.error }) : '',
        p.tools.length ? el('p', { className: 'p-meta', textContent: 'Tools: ' + p.tools.join(', ') }) : ''
      ]);
      if (p.fields.length && data.people.length) {
        for (const f of p.fields) {
          const grid = el('div', { className: 'p-grid' });
          for (const person of data.people) grid.append(el('span', { textContent: person.name }), fieldInput(p, person, f));
          row.append(el('p', { className: 'p-meta', textContent: f.label + (f.help ? ': ' + f.help : '') }), grid);
        }
      }
      list.append(row);
    }
    $('#p-installed').hidden = false;

    const models = $('#p-models-list');
    models.textContent = '';
    for (const [role, m] of Object.entries(data.models)) {
      const uses = m.uses ? entityName(m.uses) : 'Not set';
      models.append(el('tr', {}, [el('th', { textContent: ROLE[role] || role }), el('td', { textContent: uses + (m.set ? '' : m.uses ? ' (same as above)' : '') })]));
    }
    $('#p-models').hidden = false;

    const devices = $('#p-devices-list');
    devices.textContent = '';
    for (const d of data.devices) {
      devices.append(el('tr', {}, [
        el('th', { textContent: d.name }),
        el('td', { textContent: [d.kind === 'libreecho' ? 'Echo' : 'Assist satellite', d.area].filter(Boolean).join(' · ') }),
        el('td', { textContent: d.capabilities.map(c => CAN[c] || c).join(', ') || 'nothing yet' })
      ]));
    }
    $('#p-devices').hidden = !data.devices.length;
  }

  async function load() { render(await ws({ type: 'libreecho/plugins/list' })); }

  if (!window.frameElement || !hass()) { $('#p-signin').hidden = false; return; }
  load().catch(() => {});
})();
