/*
 * Alarms page: every alarm in the house, alarms that follow a calendar, each
 * person's wake-up choices and the household's. Over libreecho/alarms/* on
 * Home Assistant's websocket, like the other LibreEcho pages.
 */
(function () {
  'use strict';
  const $ = s => document.querySelector(s);
  const hass = () => (window.frameElement && window.frameElement.hass) || null;
  const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
  const SKIP = { skipped: 'skipped once', 'day off': 'day off', away: 'away' };
  let state = null;
  let editing = null;

  function el(tag, props, children) {
    const node = document.createElement(tag);
    Object.assign(node, props || {});
    for (const child of [].concat(children || [])) if (child != null) node.append(child);
    return node;
  }

  async function ws(msg) {
    $('#a-error').textContent = '';
    try {
      const data = await hass().callWS(msg);
      if (data && data.alarms) { state = data; render(); }
      return data;
    } catch (e) {
      $('#a-error').textContent = (e && e.message) || 'Home Assistant refused the request';
      throw e;
    }
  }

  const pad = n => String(n).padStart(2, '0');
  function days(list) {
    if (!list.length) return 'Once';
    if (list.length === 7) return 'Every day';
    if (list.join() === '0,1,2,3,4') return 'Weekdays';
    if (list.join() === '5,6') return 'Weekends';
    return list.map(d => DAYS[d]).join(' ');
  }
  function when(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    return d.toLocaleString(undefined, { weekday: 'short', hour: '2-digit', minute: '2-digit' });
  }
  function options(select, items, value) {
    select.textContent = '';
    for (const [v, t] of items) select.append(el('option', { value: v, textContent: t }));
    if (value !== undefined) select.value = value == null ? '' : value;
  }
  function entities(domain, filter) {
    const states = hass().states || {};
    return Object.keys(states).filter(id => id.startsWith(domain + '.') && (!filter || filter(states[id])))
      .sort().map(id => [id, (states[id].attributes.friendly_name || id)]);
  }

  function chip(text, cls) { return el('span', { className: 'a-chip ' + (cls || 'on'), textContent: text }); }

  function renderList() {
    const list = $('#a-list');
    list.textContent = '';
    if (!state.alarms.length) list.append(el('p', { className: 'a-empty', textContent: 'No alarms yet. Add one below, or say "wake me at 7" to an Echo.' }));
    for (const a of state.alarms) {
      const chips = [];
      if (a.state !== 'pending') chips.push(chip(a.state, 'warn'));
      if (a.skip) chips.push(chip('Next: ' + (SKIP[a.skip] || a.skip), 'warn'));
      if (a.kind === 'nap') chips.push(chip('Nap'));
      if (a.kind === 'calendar') chips.push(chip('Calendar'));
      if (a.sound === 'music') chips.push(chip('Music' + (a.media ? ': ' + a.media : '')));
      if (a.lights !== 'off') chips.push(chip(a.lights === 'sunrise' ? 'Sunrise' : 'Blink'));
      if (a.make_sure_up) chips.push(chip("Make sure I'm up"));
      if (a.briefing === true) chips.push(chip('Briefing'));
      if (a.skip_days_off) chips.push(chip('Skips days off'));
      if (!a.on_echo) chips.push(chip('Rings through Home Assistant', ''));
      const meta = [days(a.days), a.area || a.device, a.owner_name || 'Anyone'];
      if (a.next) meta.push('next ' + when(a.next));
      const actions = [];
      if (a.tag) {
        if (a.days.length) actions.push(el('button', { className: 'a-btn', type: 'button', textContent: a.skip === 'skipped' ? 'Unskip' : 'Skip next', onclick: () => ws({ type: 'libreecho/alarms/skip', tag: a.tag, skip: a.skip !== 'skipped' }) }));
        actions.push(el('button', { className: 'a-btn', type: 'button', textContent: 'Edit', onclick: () => edit(a) }));
        actions.push(el('button', { className: 'a-btn bad', type: 'button', textContent: 'Delete', onclick: () => ws({ type: 'libreecho/alarms/delete', tag: a.tag }) }));
      } else {
        actions.push(el('button', { className: 'a-btn bad', type: 'button', textContent: 'Delete', onclick: () => ws({ type: 'libreecho/alarms/delete', device_id: a.device_id, echo_id: a.echo_id }) }));
      }
      list.append(el('div', { className: 'a-row' }, [
        el('div', { className: 'a-time', textContent: pad(a.hour) + ':' + pad(a.minute) }),
        el('div', { className: 'a-body' }, [
          el('strong', { textContent: a.label || (a.tag ? 'Alarm' : 'Set on the Echo') }),
          el('span', { className: 'a-meta', textContent: meta.join(' · ') }),
          el('div', { className: 'a-chips' }, chips)
        ]),
        el('div', { className: 'a-actions' }, actions)
      ]));
    }
  }

  function peopleItems() { return [['', 'Anyone']].concat(state.people.map(p => [p.id, p.name])); }
  function deviceItems() { return state.devices.map(d => [d.device_id, d.area ? d.area + ' (' + d.name + ')' : d.name]); }

  function fillForm(a) {
    $('#f-time').value = a ? pad(a.hour) + ':' + pad(a.minute) : '07:00';
    options($('#f-device'), deviceItems(), a ? a.device_id : undefined);
    options($('#f-owner'), peopleItems(), a ? a.owner : '');
    $('#f-label').value = a ? a.label : '';
    for (const box of document.querySelectorAll('#f-days input')) box.checked = a ? a.days.includes(Number(box.value)) : false;
    $('#f-sound').value = a ? a.sound : 'auto';
    $('#f-media').value = a ? a.media : '';
    $('#f-lights').value = a ? a.lights : 'off';
    $('#f-briefing').value = !a || a.briefing == null ? '' : (a.briefing ? 'on' : 'off');
    $('#f-up').checked = a ? a.make_sure_up : false;
    $('#f-skip').checked = a ? a.skip_days_off : false;
    $('#a-form-title').textContent = a ? 'Change alarm' : 'New alarm';
    $('#f-save').textContent = a ? 'Save' : 'Add alarm';
    $('#f-cancel').hidden = !a;
  }

  function edit(a) { editing = a.tag; fillForm(a); $('#a-form-card').scrollIntoView({ behavior: 'smooth' }); }

  function renderRules() {
    const box = $('#a-rules');
    box.textContent = '';
    for (const r of state.rules) {
      const dev = state.devices.find(d => d.device_id === r.device_id);
      const before = r.offset_minutes >= 0 ? r.offset_minutes + ' min before' : (-r.offset_minutes) + ' min after';
      box.append(el('div', { className: 'a-row' }, [
        el('div', { className: 'a-body' }, [
          el('strong', { textContent: (hass().states[r.calendar] || {}).attributes ? hass().states[r.calendar].attributes.friendly_name || r.calendar : r.calendar }),
          el('span', { className: 'a-meta', textContent: [r.words ? 'titles with "' + r.words + '"' : 'every event', before, dev ? (dev.area || dev.name) : 'missing device', r.owner_name || 'Anyone'].join(' · ') })
        ]),
        el('div', { className: 'a-actions' }, [el('button', { className: 'a-btn bad', type: 'button', textContent: 'Delete', onclick: () => ws({ type: 'libreecho/alarms/rule_delete', rule_id: r.rule_id }) })])
      ]));
    }
    options($('#r-calendar'), entities('calendar'), $('#r-calendar').value || undefined);
    options($('#r-device'), deviceItems(), $('#r-device').value || undefined);
    options($('#r-owner'), peopleItems(), $('#r-owner').value);
  }

  function renderPeople() {
    const box = $('#a-people');
    const open = new Set([...box.querySelectorAll('details[open]')].map(d => d.dataset.id));
    box.textContent = '';
    if (!state.people.length) box.append(el('p', { className: 'a-empty', textContent: 'Add people on the Voices tab to give them their own alarms.' }));
    for (const p of state.people) {
      const id = s => 'p-' + p.id + '-' + s;
      const notify = el('select', { id: id('notify') });
      options(notify, [['', 'Home Assistant notification']].concat(
        Object.keys((hass().services || {}).notify || {}).filter(s => s.startsWith('mobile_app')).sort().map(s => ['notify.' + s, s])), p.notify || '');
      const room = el('select', { id: id('room') });
      options(room, [['', 'None']].concat(entities('sensor', s => /area|room/i.test(s.entity_id))), p.room_sensor || '');
      const details = el('details', { className: 'a-person' }, [
        el('summary', { textContent: p.name }),
        el('label', { className: 'a-check' }, [el('input', { type: 'checkbox', id: id('briefing'), checked: !!p.briefing }), 'Good-morning briefing after their alarms']),
        el('label', { className: 'a-field' }, [el('span', { textContent: 'Briefing prompt' }),
          el('textarea', { id: id('prompt'), maxLength: 1000, value: p.prompt || '', placeholder: state.default_prompt })]),
        el('div', { className: 'a-grid' }, [
          el('label', { className: 'a-field' }, [el('span', { textContent: 'Music for music alarms' }), el('input', { id: id('media'), maxLength: 200, value: p.media || '', placeholder: 'Morning playlist' })]),
          el('label', { className: 'a-field' }, [el('span', { textContent: 'Missed-alarm alerts to' }), notify]),
          el('label', { className: 'a-field' }, [el('span', { textContent: 'Room sensor (their phone)' }), room])
        ]),
        el('p', { className: 'a-actions' }, [el('button', {
          className: 'a-btn main', type: 'button', textContent: 'Save',
          onclick: () => ws({
            type: 'libreecho/alarms/person', person_id: p.id, briefing: $('#' + id('briefing')).checked,
            prompt: $('#' + id('prompt')).value, media: $('#' + id('media')).value,
            notify: notify.value || null, room_sensor: room.value || null
          })
        })])
      ]);
      details.dataset.id = p.id;
      details.open = open.has(p.id);
      box.append(details);
    }
  }

  function renderHouse() {
    const o = state.options;
    $('#h-away').checked = !!o.away_pause;
    $('#h-missed').checked = !!o.missed_alert;
    options($('#h-workday'), [['', 'None']].concat(entities('binary_sensor', s => /workday/i.test(s.entity_id))), o.workday_entity || '');
    options($('#h-daysoff'), [['', 'None']].concat(entities('calendar')), o.days_off_calendar || '');
    $('#h-ready').value = o.get_ready_minutes ?? 30;
    $('#h-watch').value = o.make_sure_up_minutes ?? 10;
    $('#h-rerings').value = o.make_sure_up_rerings ?? 2;
  }

  function render() {
    for (const id of ['#a-list-card', '#a-form-card', '#a-rules-card', '#a-people-card', '#a-house-card']) $(id).hidden = false;
    renderList();
    if (!editing && !$('#f-device').options.length) fillForm(null);
    renderRules();
    renderPeople();
    renderHouse();
  }

  function start() {
    if (!window.frameElement || !hass()) { $('#a-signin').hidden = false; return; }
    for (let d = 0; d < 7; d++) $('#f-days').append(el('label', {}, [el('input', { type: 'checkbox', value: String(d) }), DAYS[d]]));
    $('#f-cancel').onclick = () => { editing = null; fillForm(null); };
    $('#a-form').onsubmit = async e => {
      e.preventDefault();
      const [hour, minute] = $('#f-time').value.split(':').map(Number);
      const b = $('#f-briefing').value;
      const msg = {
        type: 'libreecho/alarms/save', device_id: $('#f-device').value, hour, minute,
        days: [...document.querySelectorAll('#f-days input:checked')].map(x => Number(x.value)),
        label: $('#f-label').value.trim(), owner: $('#f-owner').value || null, sound: $('#f-sound').value,
        media: $('#f-media').value.trim(), lights: $('#f-lights').value, make_sure_up: $('#f-up').checked,
        briefing: b === '' ? null : b === 'on', skip_days_off: $('#f-skip').checked
      };
      if (editing) msg.tag = editing;
      await ws(msg);
      editing = null;
      fillForm(null);
    };
    $('#r-form').onsubmit = async e => {
      e.preventDefault();
      await ws({
        type: 'libreecho/alarms/rule', calendar: $('#r-calendar').value, words: $('#r-words').value,
        offset_minutes: Number($('#r-offset').value || 0), device_id: $('#r-device').value,
        owner: $('#r-owner').value || null, lights: $('#r-lights').value, make_sure_up: $('#r-up').checked
      });
      $('#r-words').value = '';
    };
    $('#h-form').onsubmit = async e => {
      e.preventDefault();
      await ws({
        type: 'libreecho/alarms/options', away_pause: $('#h-away').checked, missed_alert: $('#h-missed').checked,
        workday_entity: $('#h-workday').value || null, days_off_calendar: $('#h-daysoff').value || null,
        get_ready_minutes: Number($('#h-ready').value || 0), make_sure_up_minutes: Number($('#h-watch').value || 10),
        make_sure_up_rerings: Number($('#h-rerings').value || 2)
      });
    };
    ws({ type: 'libreecho/alarms/list' }).catch(() => {});
    setInterval(() => { if (!document.hidden && !editing) ws({ type: 'libreecho/alarms/list' }).catch(() => {}); }, 30000);
  }

  start();
})();
