/*
 * Settings page. "Echo settings": one household value per Echo setting, pushed
 * to every Echo that follows it, and each Echo's own values
 * (libreecho/settings/*). "LibreEcho": the integration's own options and music
 * follow (libreecho/options/*, libreecho/music_follow/*). Over Home
 * Assistant's websocket, like the other LibreEcho pages.
 */
(function () {
  'use strict';
  const $ = s => document.querySelector(s);
  const hass = () => (window.frameElement && window.frameElement.hass) || null;
  const REFRESH_MS = 4000;
  let data = null;
  let view = '';

  function el(tag, props, children) {
    const node = document.createElement(tag);
    Object.assign(node, props || {});
    for (const child of [].concat(children || [])) if (child != null) node.append(child);
    return node;
  }

  async function ws(msg) {
    $('#s-error').textContent = '';
    try {
      data = await hass().callWS(msg);
      render();
      return data;
    } catch (e) {
      $('#s-error').textContent = (e && e.message) || 'Home Assistant refused the request';
      throw e;
    }
  }

  function show(setting, value) {
    if (value === null || value === undefined) return '—';
    if (setting.type === 'switch') return value ? 'On' : 'Off';
    if (setting.type === 'number') return String(Number(value)) + (setting.unit ? ' ' + setting.unit : '');
    if (setting.type === 'time') return String(value).slice(0, 5);
    return String(value);
  }

  /* A circled question mark that shows what a setting does on hover, focus or tap. */
  let tipCount = 0;
  function helpIcon(text) {
    if (!text) return null;
    const id = 's-tip-' + (++tipCount);
    const tip = el('span', { className: 's-tip', id, textContent: text });
    tip.setAttribute('role', 'tooltip');
    const button = el('button', { className: 's-help', type: 'button', textContent: '?' }, [tip]);
    button.setAttribute('aria-label', 'What this does');
    button.setAttribute('aria-describedby', id);
    button.onclick = e => { e.preventDefault(); button.focus(); };
    return button;
  }

  function labelWith(text, help, extra) {
    return el('span', { className: 's-label' }, [text, ' ', helpIcon(help), extra ? ' ' : null, extra || null]);
  }

  function same(a, b) {
    if (typeof a === 'number' || typeof b === 'number') return Math.abs(Number(a) - Number(b)) < 1e-6;
    return a === b;
  }

  /* A control for one value; onSet gets the new value. */
  function control(setting, value, onSet) {
    let input;
    if (setting.type === 'switch') {
      input = el('input', { type: 'checkbox', checked: !!value });
      input.onchange = () => onSet(input.checked);
    } else if (setting.type === 'number') {
      input = el('input', { type: 'number', value: value === null || value === undefined ? '' : String(Number(value)) });
      if (setting.min !== null) input.min = setting.min;
      if (setting.max !== null) input.max = setting.max;
      if (setting.step !== null) input.step = setting.step;
      input.onchange = () => { if (input.value !== '') onSet(Number(input.value)); };
    } else if (setting.type === 'time') {
      input = el('input', { type: 'time', value: value ? String(value).slice(0, 5) : '' });
      input.onchange = () => { if (input.value) onSet(input.value); };
    } else {
      input = el('select');
      const options = setting.options.slice();
      if (value && !options.includes(value)) options.unshift(value);
      if (value === null || value === undefined) input.append(el('option', { value: '', textContent: '—' }));
      for (const o of options) input.append(el('option', { value: o, textContent: o, selected: o === value }));
      input.onchange = () => { if (input.value) onSet(input.value); };
    }
    input.setAttribute('aria-label', setting.label);
    return el('span', { className: 's-control' }, [input, setting.type === 'number' && setting.unit ? el('span', { className: 'room-note', textContent: setting.unit }) : null]);
  }

  function applies(echo, id) {
    // The bands only count while that Echo's equaliser is Custom.
    if (!id.startsWith('equalizer_')) return true;
    const eq = echo.own.equalizer !== undefined ? echo.own.equalizer : household('equalizer');
    return eq === 'Custom';
  }

  function household(id) {
    const s = data.settings.find(x => x.id === id);
    return s ? s.household : null;
  }

  function householdRow(setting) {
    const notes = [];
    for (const echo of data.echoes) {
      if (echo.missing.includes(setting.id)) continue;
      if (setting.id in echo.own) {
        notes.push(el('span', { className: 's-own' }, [
          `${echo.name} keeps ${show(setting, echo.own[setting.id])}. `,
          el('button', {
            className: 's-btn link', type: 'button', textContent: 'Follow',
            onclick: () => ws({ type: 'libreecho/settings/follow', device_id: echo.device_id, setting: setting.id })
          }),
          ' '
        ]));
      } else if (echo.pending.includes(setting.id) && applies(echo, setting.id)) {
        notes.push(el('span', { className: 's-wait', textContent: `Sending to ${echo.name}… ` }));
      }
    }
    if (setting.id.startsWith('equalizer_') && household('equalizer') !== 'Custom') {
      notes.push(el('span', { textContent: 'Used when the equalizer is Custom. ' }));
    }
    if (setting.restarts) notes.push(el('span', { textContent: 'Each Echo reconnects to Home Assistant when this changes. ' }));
    return el('div', { className: 's-row' }, [
      labelWith(setting.label, setting.description),
      control(setting, setting.household, v => ws({ type: 'libreecho/settings/set', setting: setting.id, value: v })),
      notes.length ? el('div', { className: 's-note' }, notes) : null
    ]);
  }

  function echoRow(echo, setting) {
    if (echo.missing.includes(setting.id)) {
      return el('div', { className: 's-row' }, [
        labelWith(setting.label, setting.description),
        el('span', { className: 's-badge', textContent: 'Not on this firmware' })
      ]);
    }
    const own = setting.id in echo.own;
    const value = echo.values[setting.id];
    const note = [];
    if (own) {
      note.push(el('span', { className: 's-own' }, [
        `Its own value. The household has ${show(setting, setting.household)}. `,
        el('button', {
          className: 's-btn link', type: 'button', textContent: 'Follow the household',
          onclick: () => ws({ type: 'libreecho/settings/follow', device_id: echo.device_id, setting: setting.id })
        })
      ]));
    } else {
      note.push(el('span', { textContent: 'Follows the household. ' }));
    }
    if (echo.pending.includes(setting.id) && applies(echo, setting.id)) note.push(el('span', { className: 's-wait', textContent: ' Sending…' }));
    if (!applies(echo, setting.id)) note.push(el('span', { textContent: ' Used when the equalizer is Custom.' }));
    const shown = value === null || value === undefined ? (own ? echo.own[setting.id] : setting.household) : value;
    return el('div', { className: 's-row' }, [
      labelWith(setting.label, setting.description, own ? el('span', { className: 's-badge own', textContent: 'Own' }) : null),
      control(setting, shown, v => {
        if (!own && same(v, setting.household)) return;
        ws({ type: 'libreecho/settings/set', device_id: echo.device_id, setting: setting.id, value: v });
      }),
      el('div', { className: 's-note' }, note)
    ]);
  }

  function render() {
    if (!data) return;
    const none = !data.echoes.length;
    $('#s-none').hidden = !none;
    $('#s-main').hidden = none;
    const offline = data.echoes.filter(e => !e.online);
    const strip = $('#s-offline');
    strip.textContent = '';
    if (offline.length) {
      strip.append(el('p', {
        className: 's-strip',
        textContent: `${offline.map(e => e.name).join(', ')} ${offline.length > 1 ? 'are' : 'is'} offline. Changes reach ${offline.length > 1 ? 'them' : 'it'} when ${offline.length > 1 ? 'they come' : 'it comes'} back.`
      }));
    }
    if (none) return;

    const pick = $('#s-view');
    if (view && !data.echoes.some(e => e.device_id === view)) view = '';
    pick.textContent = '';
    pick.append(el('option', { value: '', textContent: 'Household (every Echo that follows it)', selected: !view }));
    for (const e of data.echoes) {
      const owns = Object.keys(e.own).length;
      pick.append(el('option', {
        value: e.device_id, selected: e.device_id === view,
        textContent: e.name + (owns ? ` (${owns} own)` : '') + (e.online ? '' : ' — offline')
      }));
    }
    pick.onchange = () => { view = pick.value; render(); };
    const anyOwn = data.echoes.some(e => Object.keys(e.own).length);
    const followAll = $('#s-follow-all');
    followAll.hidden = !!view || !anyOwn;
    followAll.onclick = () => {
      if (window.confirm('Every Echo drops its own values and takes the household settings. Go ahead?')) {
        ws({ type: 'libreecho/settings/follow' });
      }
    };

    const hide = $('#s-hide');
    hide.checked = !!data.hide;
    hide.onchange = () => ws({ type: 'libreecho/settings/hide', hide: hide.checked });
    const hideHelp = $('#s-hide-help');
    if (!hideHelp.firstChild) hideHelp.append(helpIcon('Hidden entities still work and can still be set here, by automations and by the libreecho.set_setting action. On a device page they sit under "hidden entities". One you show again yourself stays shown.'));

    const echo = data.echoes.find(e => e.device_id === view);
    const note = $('#s-view-note');
    note.textContent = '';
    if (echo) {
      note.append(
        'A change here gives only this Echo its own value. ',
        el('button', {
          className: 's-btn link', type: 'button', textContent: 'Use this Echo’s settings for the household',
          onclick: () => {
            if (window.confirm(`Copy every setting from ${echo.name} to the household, and send them to every Echo that follows it?`)) {
              ws({ type: 'libreecho/settings/copy_from', device_id: echo.device_id });
            }
          }
        })
      );
    }

    const box = $('#s-groups');
    box.textContent = '';
    for (const group of data.groups) {
      const settings = data.settings.filter(s => s.group === group.id);
      if (!settings.length) continue;
      const card = el('section', { className: 'room-card' }, [el('h2', { textContent: group.label })]);
      for (const s of settings) card.append(echo ? echoRow(echo, s) : householdRow(s));
      box.append(card);
    }
  }

  function busy() {
    const a = document.activeElement;
    return a && a !== document.body && $('#s-groups').contains(a) && a.tagName !== 'BUTTON';
  }


  /* -- LibreEcho's own options (formerly Configure on the integration card) -- */
  let opts = null;
  let dirty = {};

  async function owsc(msg) {
    $('#o-error').textContent = '';
    try {
      opts = await hass().callWS(msg);
      renderOptions();
      return opts;
    } catch (e) {
      $('#o-error').textContent = (e && e.message) || 'Home Assistant refused the request';
      throw e;
    }
  }

  function markDirty(key, value) {
    dirty[key] = value;
    $('#o-save').disabled = false;
    $('#o-saved').textContent = '';
  }

  function optionControl(f) {
    let input;
    if (f.choices && f.multiple) {
      // Several may be picked: a checkbox each.
      input = el('div', { className: 'o-checks' });
      const picked = new Set(f.value);
      const choices = f.choices.slice();
      for (const v of f.value) if (!choices.some(c => c.id === v)) choices.unshift({ id: v, name: v + ' (not found)' });
      if (!choices.length) input.append(el('span', { className: 'room-note', textContent: 'None in Home Assistant yet.' }));
      for (const c of choices) {
        const box = el('input', { type: 'checkbox', value: c.id, checked: picked.has(c.id) });
        box.onchange = () => markDirty(f.key, [...input.querySelectorAll('input:checked')].map(b => b.value));
        input.append(el('label', { className: 'room-check' }, [box, c.name]));
      }
      return input;
    }
    if (f.choices) {
      input = el('select');
      const values = [f.value];
      input.append(el('option', { value: '', textContent: '— none —' }));
      const choices = f.choices.slice();
      for (const v of values) if (v && !choices.some(c => c.id === v)) choices.unshift({ id: v, name: v + ' (not found)' });
      for (const c of choices) {
        input.append(el('option', { value: c.id, textContent: c.name === c.id ? c.id : `${c.name} (${c.id})`, selected: values.includes(c.id) }));
      }
      input.onchange = () => markDirty(f.key, input.value);
    } else if (f.kind === 'secret') {
      input = el('input', { type: 'password', autocomplete: 'off', placeholder: f.is_set ? 'Saved. Type to replace it.' : '' });
      input.oninput = () => markDirty(f.key, input.value);
    } else {
      input = el('input', { type: f.kind === 'url' ? 'url' : 'text', value: f.value || '' });
      input.oninput = () => markDirty(f.key, input.value);
    }
    input.setAttribute('aria-label', f.label);
    return input;
  }

  function personRow(p) {
    const name = el('input', { value: p ? p.name : '', placeholder: 'Name', maxLength: 60 });
    name.setAttribute('aria-label', 'Name');
    const where = el('select');
    where.setAttribute('aria-label', 'Room sensor');
    where.append(el('option', { value: '', textContent: '— room sensor —' }));
    for (const c of opts.locations) where.append(el('option', { value: c.id, textContent: `${c.name} (${c.id})`, selected: p && p.location === c.id }));
    const save = el('button', {
      className: 's-btn', type: 'button', textContent: p ? 'Save' : 'Add',
      onclick: () => {
        if (!name.value.trim() || !where.value) { $('#o-error').textContent = 'Give a name and pick the sensor that says their room.'; return; }
        const msg = { type: 'libreecho/music_follow/save', name: name.value.trim(), location_entity_id: where.value };
        if (p) msg.subentry_id = p.id;
        owsc(msg).catch(() => {});
      }
    });
    const remove = p ? el('button', {
      className: 's-btn', type: 'button', textContent: 'Remove',
      onclick: () => { if (window.confirm(`Stop music following ${p.name}?`)) owsc({ type: 'libreecho/music_follow/remove', subentry_id: p.id }).catch(() => {}); }
    }) : el('span');
    return el('div', { className: 'o-person' }, [name, where, save, remove]);
  }

  function renderOptions() {
    if (!opts) return;
    dirty = {};
    $('#o-save').disabled = true;
    const box = $('#o-groups');
    box.textContent = '';
    for (const g of opts.groups) {
      const fields = opts.fields.filter(f => f.group === g.id);
      const card = el('section', { className: 'room-card' }, [el('h2', { textContent: g.label }), g.help ? el('p', { className: 'room-note', textContent: g.help }) : null]);
      for (const f of fields) {
        const id = 'o-' + f.key;
        const input = optionControl(f);
        input.id = id;
        card.append(el('div', { className: 'o-field' }, [
          el('span', { className: 's-label' }, [
            el(f.multiple ? 'span' : 'label', { htmlFor: id, textContent: f.label }), ' ', helpIcon(f.help)
          ]),
          input
        ]));
      }
      box.append(card);
    }
    const people = $('#o-people');
    people.textContent = '';
    for (const p of opts.music_follow) people.append(personRow(p));
    people.append(personRow(null));
  }

  function showPage(which) {
    $('#t-echo').setAttribute('aria-selected', String(which === 'echo'));
    $('#t-opts').setAttribute('aria-selected', String(which === 'opts'));
    $('#s-echo-page').hidden = which !== 'echo';
    $('#o-main').hidden = which !== 'opts';
    if (which === 'opts' && !opts) owsc({ type: 'libreecho/options/state' }).catch(() => {});
  }

  function startOptions() {
    $('#t-echo').onclick = () => showPage('echo');
    $('#t-opts').onclick = () => showPage('opts');
    $('#o-save').onclick = async () => {
      const options = {};
      for (const [k, v] of Object.entries(dirty)) {
        const f = opts.fields.find(x => x.key === k);
        options[k] = f && f.kind === 'secret' && v === '' ? null : v;
      }
      try {
        await owsc({ type: 'libreecho/options/save', options });
        $('#o-saved').textContent = 'Saved. LibreEcho restarts with the new options.';
      } catch (e) { /* shown */ }
    };
    if (window.location.hash === '#options') showPage('opts');
  }

  function start() {
    if (!window.frameElement || !hass()) { $('#s-signin').hidden = false; return; }
    startOptions();
    ws({ type: 'libreecho/settings/state' }).catch(() => {});
    setInterval(() => {
      if (document.hidden || busy() || !window.frameElement || window.frameElement.hidden || $('#s-echo-page').hidden) return;
      ws({ type: 'libreecho/settings/state' }).catch(() => {});
    }, REFRESH_MS);
  }

  start();
})();
