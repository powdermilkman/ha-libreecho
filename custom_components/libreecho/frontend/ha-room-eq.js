/*
 * Home Assistant transport for LibreEcho-UI's room tuning page.
 *
 * The page runs in an iframe that panel.js puts in Home Assistant's sidebar,
 * so it shares Home Assistant's origin and HTTPS (a secure context for the
 * phone's microphone) and uses Home Assistant's own login: panel.js hands the
 * frame the `hass` object, and every call goes over its websocket to the
 * libreecho/* commands, which reach the Echo through ESPHome.
 *
 * This file picks the Echo, sets window.RoomEqTransport, then loads the
 * unchanged room-eq-dsp.js and room-eq.js.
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

  function transport(deviceId) {
    return {
      getState: () => ws({ type: 'libreecho/room_eq/state', device_id: deviceId }),
      startSweep: repeats => ws({ type: 'libreecho/room_eq/sweep', device_id: deviceId, repeats }),
      stopSweep: () => ws({ type: 'libreecho/room_eq/sweep', device_id: deviceId, repeats: 0 }),
      apply: change => ws(Object.assign({ type: 'libreecho/room_eq/apply', device_id: deviceId }, change))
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
    const asked = new URLSearchParams(location.search).get('device');
    const chosen = [asked, remembered()].find(id => tunable.some(e => e.device_id === id)) || tunable[0].device_id;
    remember(chosen);
    if (echoes.length > 1) {
      const select = $('#room-device');
      for (const e of echoes) {
        const o = document.createElement('option');
        o.value = e.device_id;
        o.textContent = e.room_eq ? e.name : e.name + ' (needs a firmware update)';
        o.disabled = !e.room_eq;
        o.selected = e.device_id === chosen;
        select.appendChild(o);
      }
      select.onchange = () => { remember(select.value); location.search = '?device=' + encodeURIComponent(select.value); };
      $('#room-pick').hidden = false;
    }
    self.RoomEqTransport = transport(chosen);
    await load('room-eq-dsp.js');
    await load('room-eq.js');
  }

  start().catch(e => show('#room-none', e.message));
})();
