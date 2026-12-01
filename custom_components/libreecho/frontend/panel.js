/*
 * "Room EQ" sidebar panel. Hosts room-eq.html in a same-origin iframe that
 * may use the microphone, and passes Home Assistant's `hass` object to it.
 */
class LibreEchoRoomEqPanel extends HTMLElement {
  set hass(hass) {
    this._hass = hass;
    if (this._frame) this._frame.hass = hass;
    if (this._menu) this._menu.hass = hass;
  }

  set narrow(narrow) {
    this._narrow = narrow;
    if (this._menu) this._menu.narrow = narrow;
  }

  set panel(panel) {
    this._panel = panel;
    this._render();
  }

  connectedCallback() {
    this._render();
  }

  _render() {
    if (this._frame || !this._panel) return;
    const root = this.attachShadow({ mode: 'open' });
    root.innerHTML = `
      <style>
        :host { display: block; height: 100%; }
        .wrap { display: flex; flex-direction: column; height: 100%; min-height: 100vh; }
        header { display: flex; align-items: center; gap: 4px; height: var(--header-height, 56px);
                 padding: 0 12px; flex: 0 0 auto; box-sizing: border-box;
                 background: var(--app-header-background-color, var(--primary-color));
                 color: var(--app-header-text-color, white); font-size: 20px; }
        iframe { flex: 1 1 auto; width: 100%; border: 0; display: block; }
      </style>
      <div class="wrap">
        <header><ha-menu-button></ha-menu-button><span>Room EQ</span></header>
        <iframe title="Room EQ" allow="microphone"></iframe>
      </div>`;
    this._menu = root.querySelector('ha-menu-button');
    this._menu.hass = this._hass;
    this._menu.narrow = this._narrow;
    this._frame = root.querySelector('iframe');
    this._frame.hass = this._hass;
    const config = (this._panel && this._panel.config) || {};
    this._frame.src = config.page || '/libreecho_static/room-eq.html';
  }
}

if (!customElements.get('libreecho-room-eq-panel')) {
  customElements.define('libreecho-room-eq-panel', LibreEchoRoomEqPanel);
}
