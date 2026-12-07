/*
 * Voices page: voice ID settings, the "Who's this?" list of clips nobody has
 * named, and the people voice ID knows. Runs in the iframe panel.js puts in
 * Home Assistant's sidebar and talks to the libreecho/voices/* commands over
 * Home Assistant's own websocket (hass.callWS).
 */
(function () {
  'use strict';
  const $ = s => document.querySelector(s);
  const hass = () => (window.frameElement && window.frameElement.hass) || null;
  let state = null;

  function el(tag, props, children) {
    const node = document.createElement(tag);
    Object.assign(node, props || {});
    for (const child of [].concat(children || [])) node.append(child);
    return node;
  }
  function button(text, onclick, cls) {
    return el('button', { type: 'button', className: 'v-btn' + (cls ? ' ' + cls : ''), textContent: text, onclick });
  }
  function error(text) { $('#v-error').textContent = text || ''; }

  async function ws(msg) {
    error('');
    try {
      return await hass().callWS(msg);
    } catch (e) {
      const text = (e && e.message) || 'Home Assistant refused the request';
      error(text);
      throw new Error(text);
    }
  }

  function when(iso) {
    const d = new Date(iso);
    return d.toLocaleString(undefined, { weekday: 'short', hour: 'numeric', minute: '2-digit' });
  }

  function audio(url) {
    return url ? el('audio', { controls: true, preload: 'none', src: url }) : el('span', { className: 'v-meta', textContent: 'No recording kept' });
  }

  function peopleOptions(select, placeholder) {
    select.append(el('option', { value: '', textContent: placeholder }));
    for (const p of state.people) select.append(el('option', { value: p.id, textContent: p.guest ? p.name + ' (guest)' : p.name }));
  }

  function renderSettings() {
    const s = state.settings;
    $('#v-enabled').checked = !!s.enabled;
    $('#v-hold').checked = !!s.hold_unknown;
    $('#v-threshold').value = s.threshold;
    $('#v-threshold-text').textContent = s.threshold <= 0.45 ? 'relaxed' : s.threshold >= 0.6 ? 'strict' : 'balanced';
    $('#v-days').textContent = state.unnamed_days;
    $('#v-model').textContent = state.model.ready
      ? 'Voice model loaded (' + state.model.backend + ').'
      : s.enabled ? 'Voice model loads with the first command.' : 'Turning this on downloads a 26 MB voice model once.';
    renderCheck();
    $('#v-settings').hidden = false;
  }

  /* "Is it hearing your Echos?": turning voice ID on only changes a setting;
     it hears nothing until each Echo's assistant uses LibreEcho's engine. */
  function checkLine(ok, parts) {
    return el('li', {}, [el('span', { className: ok ? 'ok' : 'no', textContent: ok ? '✓' : '✗', ariaLabel: ok ? 'Done' : 'Not done' }), el('span', {}, parts)]);
  }
  function link(text, href) { return el('a', { href, target: '_top', textContent: text }); }

  function renderCheck() {
    const box = $('#v-check'), list = $('#v-check-list'), c = state.setup;
    box.hidden = !state.settings.enabled || !c;
    if (box.hidden) return;
    list.textContent = '';
    const chosen = c.stt_chosen && c.agent_chosen;
    list.append(checkLine(chosen, chosen
      ? ['Your usual speech-to-text engine and conversation agent are chosen in LibreEcho.']
      : ['Choose your usual ', c.stt_chosen ? '' : 'speech-to-text engine', c.stt_chosen || c.agent_chosen ? '' : ' and ', c.agent_chosen ? '' : 'conversation agent', ' in ', link('Settings → LibreEcho', '/libreecho#settings'), '. That adds "Voice ID speech-to-text" and "Speaker-aware assistant".']));
    if (!c.echoes.length) list.append(checkLine(false, ['No Echo found. Add your Echo with the ESPHome integration.']));
    for (const e of c.echoes) {
      const where = e.pipeline ? 'the "' + e.pipeline + '" assistant' + (e.preferred ? ' (your preferred one)' : '') : 'no assistant';
      if (e.uses_stt && e.uses_agent) {
        list.append(checkLine(true, [e.name + ' uses ' + where + ', which hears voices and tells the assistant who is speaking.']));
        continue;
      }
      const missing = [e.uses_stt ? '' : '"Voice ID speech-to-text" as its speech-to-text', !e.uses_stt && !e.uses_agent ? ' and ' : '', e.uses_agent ? '' : '"Speaker-aware assistant" as its conversation agent'].join('');
      list.append(checkLine(false, [e.name + ' uses ' + where + '. In ', link('Voice assistants', '/config/voice-assistants/assistants'), ', choose ' + missing + (e.uses_stt ? '' : '. Until then this Echo\'s voice is never heard') + '.']));
    }
    const h = c.heard;
    list.append(checkLine(h.count > 0 && !h.problem, h.count
      ? ['Heard ' + h.count + ' command' + (h.count === 1 ? '' : 's') + ' since Home Assistant started, the last ' + when(h.last) + '.' + (h.problem ? ' ' + h.problem : '')]
      : ['No commands heard yet. Talk to an Echo once the steps above are done.']));
  }

  function renderInbox() {
    const list = $('#v-inbox-list');
    list.textContent = '';
    if (!state.inbox.length) {
      list.append(el('p', { className: 'v-empty', textContent: state.settings.enabled ? 'Nothing waiting. Unrecognised voices will show up here.' : 'Turn on voice ID to start.' }));
    }
    for (const clip of state.inbox) {
      const pick = el('select', { ariaLabel: 'Who is this?' });
      peopleOptions(pick, state.people.length ? 'Who is this?' : 'Nobody named yet');
      pick.disabled = !state.people.length;
      const name = el('input', { type: 'text', placeholder: 'New person', maxLength: 64, ariaLabel: 'New person' });
      const save = button('Save', async () => {
        const msg = { type: 'libreecho/voices/label', clip_ids: [clip.id] };
        if (pick.value) msg.person_id = pick.value;
        else if (name.value.trim()) msg.new_person = name.value.trim();
        else { error('Choose who this is, or type a new name.'); return; }
        await ws(msg);
        load();
      }, 'go');
      const guest = button('A guest', async () => {
        const g = state.people.find(p => p.guest);
        await ws(Object.assign({ type: 'libreecho/voices/label', clip_ids: [clip.id] }, g ? { person_id: g.id } : { new_person: 'Guest', guest: true }));
        load();
      });
      const drop = button('Delete', async () => { await ws({ type: 'libreecho/voices/clips/delete', clip_ids: [clip.id] }); load(); }, 'bad');
      const meta = [when(clip.created), clip.device_name, clip.guess ? 'sounds a little like ' + clip.guess : ''].filter(Boolean).join(' · ');
      list.append(el('div', { className: 'v-row' }, [
        clip.text ? el('p', { className: 'v-quote', textContent: '"' + clip.text + '"' }) : '',
        el('span', { className: 'v-meta', textContent: meta }),
        audio(clip.audio_url),
        el('div', { className: 'v-actions' }, [pick, name, save]),
        el('div', { className: 'v-actions' }, [guest, drop])
      ]));
    }
    $('#v-inbox').hidden = false;
  }

  function personEntities() {
    const states = (hass() && hass().states) || {};
    return Object.keys(states).filter(id => id.startsWith('person.')).sort()
      .map(id => ({ id, name: (states[id].attributes && states[id].attributes.friendly_name) || id }));
  }

  // Reminders waiting for this person: said after their next answer once an Echo recognises them.
  function reminders(p) {
    const box = el('div', { className: 'v-clips' });
    for (const r of p.reminders || []) {
      box.append(el('div', { className: 'v-actions' }, [
        el('span', { className: 'v-meta', textContent: 'Reminder' + (r.from ? ' from ' + r.from : '') + ': ' + r.text }),
        button('Delete', async () => { await ws({ type: 'libreecho/voices/reminders/delete', reminder_id: r.id }); load(); }, 'bad')
      ]));
    }
    const text = el('input', { type: 'text', placeholder: 'Remind ' + p.name + ' to…', maxLength: 300, ariaLabel: 'New reminder for ' + p.name });
    const add = button('Add reminder', async () => {
      if (!text.value.trim()) { error('Type what to remind ' + p.name + ' about.'); return; }
      await ws({ type: 'libreecho/voices/reminders/add', person_id: p.id, text: text.value.trim() });
      load();
    });
    box.append(el('div', { className: 'v-actions' }, [text, add]));
    return box;
  }

  /* "Say it as": the spelling only reaches the speaker through LibreEcho's
     "Names said right" text-to-speech engine. */
  function sayNote() {
    const c = state.setup;
    if (!c) return '';
    if (!c.tts_chosen) {
      return el('p', { className: 'v-error' }, ['To use this, choose your usual text-to-speech engine in ', link('Settings → LibreEcho', '/libreecho#settings'), ', then "Names said right" as the text-to-speech of your voice assistant.']);
    }
    const missing = (c.echoes || []).filter(e => !e.uses_tts).map(e => e.pipeline ? '"' + e.pipeline + '"' : e.name);
    if (!missing.length) return '';
    return el('p', { className: 'v-error' }, ['In ', link('Voice assistants', '/config/voice-assistants/assistants'), ', choose "Names said right" as the text-to-speech of ' + [...new Set(missing)].join(', ') + '.']);
  }

  async function hearName(p) {
    error('');
    try {
      // The default assistant's engine, language and voice, so it sounds like replies do.
      const h = state.setup.hear;
      const name = h.respells ? p.spoken_name : (p.pronunciation || p.spoken_name);
      const body = { engine_id: h.engine_id, message: 'Hi ' + name + ', this is how I say your name.', cache: false };
      if (h.language) body.language = h.language;
      if (h.voice) body.options = { voice: h.voice };
      const res = await hass().callApi('POST', 'tts_get_url', body);
      await new Audio(res.path || res.url).play();
    } catch (e) {
      error((e && (e.body && e.body.message || e.message)) || 'Text-to-speech failed');
    }
  }

  function renderPeople() {
    const list = $('#v-people-list');
    list.textContent = '';
    if (!state.people.length) list.append(el('p', { className: 'v-empty', textContent: 'Nobody yet. Name a clip above to add someone.' }));
    for (const p of state.people) {
      const link = el('select', { ariaLabel: 'Home Assistant person' });
      link.append(el('option', { value: '', textContent: 'Not linked to a Home Assistant person' }));
      for (const e of personEntities()) link.append(el('option', { value: e.id, textContent: e.name, selected: e.id === p.person_entity_id }));
      link.onchange = async () => { await ws({ type: 'libreecho/voices/person/update', person_id: p.id, person_entity_id: link.value || null }); load(); };
      const rename = button('Rename', async () => {
        const name = prompt('New name', p.name);
        if (name && name.trim()) { await ws({ type: 'libreecho/voices/person/update', person_id: p.id, name: name.trim() }); load(); }
      });
      const clips = el('div', { className: 'v-clips', hidden: true });
      const listen = button('Clips', async () => {
        if (!clips.hidden) { clips.hidden = true; return; }
        const items = await ws({ type: 'libreecho/voices/person/clips', person_id: p.id });
        clips.textContent = '';
        for (const c of items) {
          clips.append(el('div', { className: 'v-row' }, [
            el('span', { className: 'v-meta', textContent: [when(c.created), c.device_name, c.text ? '"' + c.text + '"' : ''].filter(Boolean).join(' · ') }),
            audio(c.audio_url),
            el('div', { className: 'v-actions' }, [
              button('Not ' + p.name, async () => { await ws({ type: 'libreecho/voices/clips/delete', clip_ids: [c.id] }); load(); }, 'bad')
            ])
          ]));
        }
        clips.hidden = false;
      });
      const forget = button('Forget', async () => {
        if (!confirm('Forget ' + p.name + ' and delete their ' + p.clips + ' clips?')) return;
        await ws({ type: 'libreecho/voices/person/delete', person_id: p.id });
        load();
      }, 'bad');
      const call = el('input', { type: 'text', value: p.call_name || '', placeholder: 'Call them ' + p.name, maxLength: 64, ariaLabel: 'What the assistant calls ' + p.name });
      call.onchange = async () => { await ws({ type: 'libreecho/voices/person/update', person_id: p.id, call_name: call.value.trim() || null }); load(); };
      const style = el('select', { ariaLabel: 'Reply length for ' + p.name });
      for (const [value, label] of [['short', 'Short replies'], ['normal', 'Normal replies'], ['chatty', 'Chatty replies']]) {
        style.append(el('option', { value, textContent: label, selected: value === (p.reply_style || 'normal') }));
      }
      style.onchange = async () => { await ws({ type: 'libreecho/voices/person/update', person_id: p.id, reply_style: style.value }); load(); };
      const say = el('input', { type: 'text', value: p.pronunciation || '', placeholder: 'Say ' + p.spoken_name + ' as…', maxLength: 64, ariaLabel: 'How to say ' + p.spoken_name + ', spelled the way it sounds' });
      say.onchange = async () => { await ws({ type: 'libreecho/voices/person/update', person_id: p.id, pronunciation: say.value.trim() || null }); load(); };
      const hear = button('Hear it', () => hearName(p));
      hear.disabled = !state.setup || !state.setup.hear;
      hear.title = hear.disabled ? 'Give your default voice assistant a text-to-speech engine first' : 'Hear how replies say ' + p.spoken_name;
      const heard = p.last_heard ? 'last heard ' + when(p.last_heard.when) + (p.last_heard.device_name ? ' on ' + p.last_heard.device_name : '') : '';
      list.append(el('div', { className: 'v-row' }, [
        el('div', { className: 'v-head' }, [el('strong', { textContent: p.name }), el('span', { className: 'v-meta', textContent: [(p.guest ? 'guest' : ''), p.clips + ' clip' + (p.clips === 1 ? '' : 's'), heard].filter(Boolean).join(' · ') })]),
        p.guest || p.person_entity_id ? '' : el('p', { className: 'v-error', textContent: 'Link ' + p.name + ' to a Home Assistant person so reminders, calendars and accounts know who they are.' }),
        p.guest ? '' : el('div', { className: 'v-actions' }, [link]),
        p.guest ? '' : el('div', { className: 'v-actions' }, [call, style]),
        p.guest ? '' : el('div', { className: 'v-actions' }, [el('span', { className: 'v-meta', textContent: 'Say ' + p.spoken_name + ' as' }), say, hear]),
        p.guest || !p.pronunciation ? '' : sayNote(),
        el('div', { className: 'v-actions' }, [rename, listen, forget]),
        clips,
        p.guest ? '' : reminders(p)
      ]));
    }
    $('#v-people').hidden = false;
  }

  async function load() {
    state = await ws({ type: 'libreecho/voices/state' });
    renderSettings();
    renderInbox();
    renderPeople();
  }

  /* New clips and the setup check update by themselves, but never while
     someone is typing, choosing or listening. */
  const shape = s => JSON.stringify([s.inbox.map(c => c.id), s.people.map(p => [p.id, p.name, p.clips, p.person_entity_id, p.call_name, p.reply_style, p.pronunciation, p.last_heard && p.last_heard.when]), s.setup]);
  async function refresh() {
    if (document.hidden || !state) return;
    const busy = document.activeElement && document.activeElement !== document.body;
    const playing = [...document.querySelectorAll('audio')].some(a => !a.paused);
    if (busy || playing) return;
    try {
      const next = await hass().callWS({ type: 'libreecho/voices/state' });
      if (shape(next) !== shape(state)) { state = next; renderSettings(); renderInbox(); renderPeople(); }
    } catch (_) { /* shown on the next action */ }
  }

  async function setting(change) {
    try {
      state.settings = await ws(Object.assign({ type: 'libreecho/voices/settings' }, change));
    } finally {
      load();
    }
  }

  function start() {
    if (!window.frameElement || !hass()) { $('#v-signin').hidden = false; return; }
    $('#v-enabled').onchange = e => {
      $('#v-model').textContent = e.target.checked && !state.model.ready ? 'Downloading the voice model…' : '';
      setting({ enabled: e.target.checked });
    };
    $('#v-hold').onchange = e => {
      if (!e.target.checked && state.inbox.length && !confirm('Also delete the ' + state.inbox.length + ' clips waiting for a name?')) { e.target.checked = true; return; }
      setting({ hold_unknown: e.target.checked });
    };
    $('#v-threshold').onchange = e => setting({ threshold: Number(e.target.value) });
    load().catch(() => {});
    setInterval(refresh, 10000);
  }

  start();
})();
