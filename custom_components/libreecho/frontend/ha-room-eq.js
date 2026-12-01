/*
 * Home Assistant transport for LibreEcho-UI's room tuning page.
 *
 * The page runs in an iframe that panel.js puts in Home Assistant's sidebar,
 * so it shares Home Assistant's origin and HTTPS (a secure context for the
 * phone's microphone) and uses Home Assistant's own login: panel.js hands the
 * frame the `hass` object, and every call goes over its websocket to the
 * libreecho/* commands, which reach the Echo through ESPHome.
 *
 * This file sets window.RoomEqTransport, with the optional methods that let
 * the page list the Echos and make them chime to find the nearest one, then
 * loads the unchanged room-eq-dsp.js and room-eq.js.
 */
(function () {
  'use strict';
  const $ = s => document.querySelector(s);
  const hass = () => (window.frameElement && window.frameElement.hass) || null;

  function show(id, text) {
    const el = $(id);
    el.hidden = false;
    if (text) el.querySelector('p').textContent = text;
  }

  async function ws(msg) {
    const h = hass();
    if (!h) throw new Error('Home Assistant is not connected');
    try {
      return await h.callWS(msg);
    } catch (e) {
      throw new Error((e && e.message) || 'Home Assistant refused the request');
    }
  }

  /* An Echo's label on the page: its room when that names one Echo. */
  function labels(echoes) {
    const perArea = {};
    for (const e of echoes) if (e.area) perArea[e.area] = (perArea[e.area] || 0) + 1;
    return echoes.map(e => ({
      id: e.device_id,
      name: !e.area ? e.name : perArea[e.area] === 1 ? e.area : e.area + ' (' + e.name + ')'
    }));
  }

  /* The page's transport, plus the optional methods room-eq.js uses to ask
     "Which Echo?" (listEchos, identify, select, current). */
  function transport(echoes, preselected) {
    let deviceId = preselected || (echoes.length === 1 ? echoes[0].device_id : null);
    const target = () => {
      if (!deviceId) throw new Error('Pick the Echo to tune first');
      return deviceId;
    };
    return {
      listEchos: async () => labels(echoes),
      identify: list => ws({ type: 'libreecho/room_eq/ident', device_ids: list.map(e => e.id) }),
      select: async id => { deviceId = id; remember(id); },
      current: () => deviceId || '',
      getState: async () => ws({ type: 'libreecho/room_eq/state', device_id: target() }),
      startSweep: async repeats => ws({ type: 'libreecho/room_eq/sweep', device_id: target(), repeats }),
      stopSweep: async () => ws({ type: 'libreecho/room_eq/sweep', device_id: target(), repeats: 0 }),
      apply: async change => ws(Object.assign({ type: 'libreecho/room_eq/apply', device_id: target() }, change))
    };
  }

  function load(src) {
    return new Promise((resolve, reject) => {
      const s = document.createElement('script');
      s.src = src;
      s.onload = resolve;
      s.onerror = () => reject(new Error('Could not load ' + src));
      document.body.appendChild(s);
    });
  }

  function remember(id) { try { localStorage.setItem('libreecho-room-eq-device', id); } catch (_) {} }
  function remembered() { try { return localStorage.getItem('libreecho-room-eq-device'); } catch (_) { return null; } }

  async function start() {
    if (!window.frameElement || !hass()) { show('#room-signin'); return; }
    if (!self.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      show('#room-insecure');
      return;
    }
    let echoes;
    try {
      echoes = await ws({ type: 'libreecho/devices' });
    } catch (e) {
      show('#room-none', e.message);
      return;
    }
    const tunable = echoes.filter(e => e.room_eq);
    if (!tunable.length) {
      show('#room-none', echoes.length
        ? 'None of your Echos offers room EQ yet. Update their firmware, then check they are connected in the ESPHome integration.'
        : 'Add your Echo with the ESPHome integration first, then come back here.');
      return;
    }
    // ?device= (from a link) or the Echo tuned last time is preselected;
    // otherwise the page asks "Which Echo?" and can find it by sound.
    const asked = new URLSearchParams(location.search).get('device');
    const chosen = [asked, remembered()].find(id => tunable.some(e => e.device_id === id)) || null;
    self.RoomEqTransport = transport(tunable, chosen);
    await load('room-eq-dsp.js');
    await load('room-eq.js');
  }

  start().catch(e => show('#room-none', e.message));
})();
