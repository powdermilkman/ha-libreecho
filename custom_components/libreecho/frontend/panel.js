/*
 * The LibreEcho sidebar entry. One entry with a tab per page (Room EQ,
 * Voices). Each page runs in a same-origin iframe that may use the
 * microphone and is handed Home Assistant's `hass` object. A page is loaded
 * the first time its tab is opened and then kept, so switching tabs does not
 * lose a sweep in progress or an unsaved name.
 *
 * The open tab is in the address (#voices), so a link or a reload lands on it.
 */
class LibreEchoPanel extends HTMLElement {
  set hass(hass) {
    this._hass = hass;
    for (const frame of this._frames ? this._frames.values() : []) frame.hass = hass;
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
    this._onHash = () => this._show(this._fromHash());
    window.addEventListener('hashchange', this._onHash);
  }

  disconnectedCallback() {
    window.removeEventListener('hashchange', this._onHash);
  }

  _pages() {
    const config = (this._panel && this._panel.config) || {};
    if (Array.isArray(config.pages) && config.pages.length) return config.pages;
    return [{ id: 'page', title: config.title || 'LibreEcho', page: config.page }];
  }

  _fromHash() {
    const id = decodeURIComponent(window.location.hash.slice(1));
    const pages = this._pages();
    return (pages.find((p) => p.id === id) || pages[0]).id;
  }

  _render() {
    if (this._frames || !this._panel) return;
    const config = this._panel.config || {};
    const pages = this._pages();
    const root = this.attachShadow({ mode: 'open' });
    root.innerHTML = `
      <style>
        :host { display: block; height: 100%; }
        .wrap { display: flex; flex-direction: column; height: 100%; min-height: 100vh; }
        header { display: flex; align-items: center; gap: 4px; min-height: var(--header-height, 56px);
                 padding: 0 12px; flex: 0 0 auto; box-sizing: border-box; flex-wrap: wrap;
                 background: var(--app-header-background-color, var(--primary-color));
                 color: var(--app-header-text-color, white); }
        .title { font-size: 20px; margin-right: 12px; }
        nav { display: flex; gap: 4px; overflow-x: auto; align-self: stretch; }
        nav[hidden] { display: none; }
        nav button { font: inherit; font-size: 14px; font-weight: 500; letter-spacing: .02em;
                     color: inherit; background: none; border: 0; border-bottom: 2px solid transparent;
                     padding: 0 14px; min-height: 48px; cursor: pointer; opacity: .75; white-space: nowrap; }
        nav button[aria-selected="true"] { opacity: 1; border-bottom-color: currentColor; }
        nav button:focus-visible { outline: 2px solid currentColor; outline-offset: -4px; }
        .frames { flex: 1 1 auto; display: flex; flex-direction: column; }
        iframe { flex: 1 1 auto; width: 100%; border: 0; display: block; }
        iframe[hidden] { display: none; }
      </style>
      <div class="wrap">
        <header>
          <ha-menu-button></ha-menu-button>
          <span class="title"></span>
          <nav role="tablist"></nav>
        </header>
        <div class="frames"></div>
      </div>`;
    this._menu = root.querySelector('ha-menu-button');
    this._menu.hass = this._hass;
    this._menu.narrow = this._narrow;
    root.querySelector('.title').textContent = config.title || 'LibreEcho';
    this._nav = root.querySelector('nav');
    this._nav.hidden = pages.length < 2;
    this._box = root.querySelector('.frames');
    this._frames = new Map();
    this._tabs = new Map();
    for (const page of pages) {
      const tab = document.createElement('button');
      tab.type = 'button';
      tab.setAttribute('role', 'tab');
      tab.textContent = page.title;
      tab.addEventListener('click', () => {
        if (window.location.hash.slice(1) !== page.id) {
          history.replaceState(history.state, '', '#' + encodeURIComponent(page.id));
        }
        this._show(page.id);
      });
      this._nav.append(tab);
      this._tabs.set(page.id, tab);
    }
    this._show(this._fromHash());
  }

  _show(id) {
    if (!this._frames) return;
    const page = this._pages().find((p) => p.id === id);
    if (!page) return;
    if (!this._frames.has(id)) {
      const frame = document.createElement('iframe');
      frame.allow = 'microphone';
      frame.title = page.title;
      frame.hass = this._hass;
      frame.src = page.page;
      this._box.append(frame);
      this._frames.set(id, frame);
    }
    for (const [key, frame] of this._frames) frame.hidden = key !== id;
    for (const [key, tab] of this._tabs) tab.setAttribute('aria-selected', String(key === id));
  }
}

if (!customElements.get('libreecho-panel')) {
  customElements.define('libreecho-panel', LibreEchoPanel);
}
