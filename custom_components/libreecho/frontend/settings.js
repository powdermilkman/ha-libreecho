/*
 * Settings page: one household value per Echo setting, pushed to every Echo
 * that follows it, and each Echo's own values. Over libreecho/settings/* on
 * Home Assistant's websocket, like the other LibreEcho pages.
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
    if (setting.description) notes.push(el('span', { textContent: setting.description }));
    return el('div', { className: 's-row' }, [
      el('span', { className: 's-label', textContent: setting.label }),
      control(setting, setting.household, v => ws({ type: 'libreecho/settings/set', setting: setting.id, value: v })),
      notes.length ? el('div', { className: 's-note' }, notes) : null
    ]);
  }

  function echoRow(echo, setting) {
    if (echo.missing.includes(setting.id)) {
      return el('div', { className: 's-row' }, [
        el('span', { className: 's-label', textContent: setting.label }),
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
      el('span', { className: 's-label' }, [setting.label, ' ', own ? el('span', { className: 's-badge own', textContent: 'Own' }) : null]),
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

  function start() {
    if (!window.frameElement || !hass()) { $('#s-signin').hidden = false; return; }
    ws({ type: 'libreecho/settings/state' }).catch(() => {});
    setInterval(() => {
      if (document.hidden || busy() || !window.frameElement || window.frameElement.hidden) return;
      ws({ type: 'libreecho/settings/state' }).catch(() => {});
    }, REFRESH_MS);
  }

  start();
})();
