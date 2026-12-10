/*
 * work-integra-strip-card – Kanalzüge für Endnutzer (Fader + Live-Pegel + Stumm)
 * Teil der Integration "Work Pro Integra" (wird automatisch geladen).
 *
 *   type: custom:work-integra-strip-card
 *   title: Mikrofone
 *   step: 3                 # dB je Tipp auf Leiser/Lauter (Standard 3)
 *   channels:
 *     - name: Handfunk
 *       icon: mdi:microphone
 *       gain: number.integra_in5_lautstarke
 *       mute: switch.integra_in5_mute
 *       meter: in5           # in1..in16 / out1..out16 (optional)
 *       # Stereo/Gruppen: gain, mute und meter dürfen Listen sein, z. B.
 *       #   gain: [number.integra_in3_lautstarke, number.integra_in4_lautstarke]
 *       #   meter: [in3, in4]   (angezeigt wird der lautere Kanal)
 *       min: -50             # Fader-Bereich für den Nutzer (optional)
 *       max: 6
 *
 * Größe: row_height (Standard 104 px) skaliert Schrift, Tasten und Fader mit.
 *        row_height: fill  -> Zeilen füllen die sichtbare Höhe des Browsers
 *        (für Wandpanels/Kiosk, passt sich bei Größenänderung an).
 *        fill_rows: 4  -> Höhe so aufteilen, als hätte die Karte 4 Zeilen
 *        (gleich hohe Zeilen in nebeneinanderliegenden Karten).
 * Farben: dark: true -> immer dunkles Design, unabhängig vom Hell-/Dunkelmodus
 *         des Geräts (z. B. Wandpanel, dessen Browser im Hellmodus läuft).
 *
 * Bedienung: Fader ziehen oder tippen (sendet schon beim Ziehen), Tasten − / +
 * für feste Schritte, große Taste links schaltet den Kanal an/aus (Mute).
 * Der Pegel läuft als Leuchtband im Fader (Websocket, keine Entitäten).
 */

const STRIP_VERSION = "1.9.5";
const S_SEND_INTERVAL = 100;   // ms zwischen zwei Sendungen beim Ziehen
const S_HOLD = 2500;           // ms, in denen der gesendete Wert Vorrang hat
const M_MIN = -60, M_MAX = 0;  // Skala des Pegelbands
const PEAK_HOLD = 1200;

const sclamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

class WorkIntegraStripCard extends HTMLElement {
  static getStubConfig() {
    return { title: "Kanäle", channels: [{ name: "Kanal 1", gain: "number.x", mute: "switch.x", meter: "in1" }] };
  }

  setConfig(config) {
    if (!Array.isArray(config.channels) || !config.channels.length) {
      throw new Error("Bitte 'channels' mit mindestens einem Kanal angeben.");
    }
    this._config = {
      title: config.title || "",
      step: Number(config.step) || 3,
      entry_id: config.entry_id,
      fill: config.row_height === "fill",
      dark: config.dark === true,
      fill_rows: Number(config.fill_rows) || 0,
      row_height: Number(config.row_height) || 104,
      channels: config.channels.map((c) => {
        const list = (v) => (Array.isArray(v) ? v : v ? [v] : []).map(String);
        const meters = list(c.meter).map((x) => /^(in|out)(\d+)$/.exec(x))
          .filter(Boolean).map((m) => ({ side: m[1], idx: Number(m[2]) - 1 }));
        return {
          name: c.name || "", icon: c.icon || "mdi:tune-vertical",
          gains: list(c.gain), mutes: list(c.mute),
          meters, meter: meters.length ? meters : null,
          min: c.min !== undefined ? Number(c.min) : -60, max: c.max !== undefined ? Number(c.max) : 6,
        };
      }),
    };
    this._v = this._config.channels.map(() => null);
    this._hold = [];
    this._lvl = this._config.channels.map(() => ({ db: null, peak: null, peakT: 0 }));
    this._build();
    if (this._hass) this._update();
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (!this._config) return;
    this._update();
    if (first && this.isConnected) this._subscribe();
  }

  connectedCallback() {
    if (this._hass) this._subscribe();
    if (this._config?.fill && !this._onResize) {
      this._onResize = () => this._refit();
      window.addEventListener("resize", this._onResize);
      // Layout kann sich ohne resize-Ereignis ändern (Kiosk blendet Kopfzeile aus,
      // Seite lädt langsam) -> regelmäßig prüfen, neu gebaut wird nur bei Änderung
      this._fitTimer = setInterval(() => this._refit(), 1000);
      requestAnimationFrame(() => this._refit());
    }
  }
  disconnectedCallback() {
    this._unsubscribe();
    if (this._onResize) { window.removeEventListener("resize", this._onResize); this._onResize = null; }
    clearInterval(this._fitTimer);
    this._fitTimer = null;
    this._fitKey = null;
  }

  // Zeilenhöhe so wählen, dass alle Kanäle in die sichtbare Höhe passen
  _fitTop() {
    return Math.max(0, Math.min(this.getBoundingClientRect().top || 0, window.innerHeight / 2));
  }

  _fitHeight() {
    const n = Math.max(this._config.fill_rows, this._config.channels.length);
    const top = this._fitTop();
    const title = this._config.title ? 44 : 0;
    const avail = window.innerHeight - top - title - 34;
    return Math.max(64, Math.floor((avail - (n - 1) * 14) / n) - (this._fitAdj || 0));
  }

  _refit(correct = true) {
    if (!this._config?.fill || !this.isConnected || !window.innerHeight) return;
    if (correct) {
      // nur neu rechnen, wenn sich Fensterhöhe oder Position der Karte geändert hat
      const key = `${window.innerHeight}|${Math.round(this._fitTop())}`;
      if (key === this._fitKey) return;
      this._fitKey = key;
      this._fitAdj = 0;
    }
    const rh = this._fitHeight();
    if (Math.abs(rh - (this._rh || 0)) >= 4) {
      this._build();
      if (this._hass) this._update();
    }
    // Korrektur: tatsächliche Kartenhöhe messen, Überstand auf die Zeilen verteilen
    if (correct) requestAnimationFrame(() => {
      const card = this.shadowRoot?.querySelector("ha-card");
      const bottom = Math.max(this.getBoundingClientRect().bottom, card ? card.getBoundingClientRect().bottom : 0);
      const over = Math.ceil(bottom - window.innerHeight + 2);
      if (over > 0) {
        this._fitAdj = Math.ceil(over / this._config.channels.length);
        this._refit(false);
      }
    });
  }

  getCardSize() { return 1 + this._config.channels.length * 2; }
  getGridOptions() { return { columns: 12, min_columns: 6, rows: "auto" }; }

  // ------------------------------------------------------------ Pegel-Stream
  _needsMeters() { return this._config.channels.some((c) => c.meter); }

  async _subscribe() {
    if (!this._needsMeters() || this._unsub || this._subscribing || !this._hass) return;
    this._subscribing = true;
    const msg = { type: "work_integra/subscribe_meters", interval: 0.1 };
    if (this._config.entry_id) msg.entry_id = this._config.entry_id;
    try {
      this._unsub = await this._hass.connection.subscribeMessage((d) => this._onLevels(d), msg);
    } catch (err) {
      console.warn("work-integra-strip-card: Pegel nicht verfügbar", err);
    } finally {
      this._subscribing = false;
    }
    if (!this.isConnected) this._unsubscribe();
  }

  _unsubscribe() {
    if (this._unsub) {
      try { this._unsub(); } catch (_e) { /* Verbindung bereits weg */ }
      this._unsub = null;
    }
  }

  _onLevels(d) {
    const now = Date.now();
    this._config.channels.forEach((c, i) => {
      if (!c.meter) return;
      let db = null;
      for (const m of c.meters) {
        const v = (d[m.side] || [])[m.idx];
        if (typeof v === "number" && (db === null || v > db)) db = v;
      }
      const l = this._lvl[i];
      l.db = db;
      if (l.db !== null && (l.peak === null || l.db >= l.peak || now - l.peakT > PEAK_HOLD)) {
        l.peak = l.db; l.peakT = now;
      }
    });
    if (!this._raf) this._raf = requestAnimationFrame(() => { this._raf = null; this._renderMeters(); });
  }

  // ------------------------------------------------------------ Aufbau
  _build() {
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    const rh = this._config.fill && this.isConnected ? this._fitHeight() : this._config.row_height;
    this._rh = rh;
    const k = rh / 104;
    const px = (v, max = Infinity) => `${Math.round(Math.min(v * k, max))}px`;
    this.shadowRoot.innerHTML = `
      <style>
        :host { display: block; font-size: ${Math.max(14, Math.round(14 * Math.sqrt(k)))}px; }
        ${this._config.dark ? `:host {
          --primary-text-color: #ececec; --secondary-background-color: #2a2a2a;
          --disabled-text-color: #6f6f6f; --primary-color: #0a8fd8;
          color-scheme: dark; }
        ha-card { background: #121212 !important; border: none !important; box-shadow: none !important; }` : ""}
        ha-card { display: block; padding: 14px 16px 16px; box-sizing: border-box; container-type: inline-size; }
        .title { font-size: 1.3em; font-weight: 600; margin: 0 2px 12px; color: var(--primary-text-color); }
        .row { display: grid; grid-template-columns: min(${px(92, 190)}, 17vw) min(${px(52, 120)}, 10vw) 1fr min(${px(52, 120)}, 10vw); gap: min(${px(10, 18)}, 1.6vw);
               grid-template-columns: min(${px(92, 190)}, 16cqw) min(${px(52, 120)}, 10cqw) 1fr min(${px(52, 120)}, 10cqw); gap: min(${px(10, 18)}, 1.6cqw); align-items: center;
               height: ${rh}px; margin-bottom: ${px(12, 14)}; }
        .row:last-child { margin-bottom: 0; }
        .onoff { height: 100%; border: none; border-radius: ${px(18)}; cursor: pointer; display: flex;
                 flex-direction: column; align-items: center; justify-content: center; gap: 4px;
                 font: inherit; color: #fff; -webkit-tap-highlight-color: transparent; touch-action: manipulation;
                 background: var(--success-color, #2e9e4f); transition: background .15s; }
        .onoff.off { background: var(--error-color, #d33); }
        .onoff ha-icon { --mdc-icon-size: ${px(30)}; }
        .onoff .st { font-size: ${px(14)}; font-weight: 700; letter-spacing: .06em; }
        .step { height: ${px(72, 150)}; border: none; border-radius: ${px(16)}; cursor: pointer; font: inherit;
                font-size: ${px(26, 56)}; font-weight: 600; line-height: 1; color: var(--primary-text-color);
                background: var(--secondary-background-color, rgba(127,127,127,.15));
                -webkit-tap-highlight-color: transparent; touch-action: manipulation; }
        .step:active { filter: brightness(1.3); }
        .fader { position: relative; height: 100%; border-radius: ${px(18)}; overflow: hidden; cursor: pointer;
                 background: var(--secondary-background-color, rgba(127,127,127,.15)); touch-action: none;
                 user-select: none; -webkit-user-select: none; }
        .fill { position: absolute; inset: 0 auto 0 0; width: 0; border-radius: ${px(18)} 0 0 ${px(18)};
                background: var(--primary-color); opacity: .85; }
        .fader.muted .fill { background: var(--disabled-text-color, #888); opacity: .5; }
        .knob { position: absolute; top: ${px(58)}; bottom: ${px(6)}; width: ${px(6)}; margin-left: -${px(3)}; border-radius: ${px(3)};
                background: #fff; box-shadow: 0 0 6px rgba(0,0,0,.5); }
        .label { position: absolute; left: ${px(14)}; top: ${px(8)}; right: ${px(14)}; display: flex; flex-direction: column;
                 gap: 2px; pointer-events: none; color: var(--primary-text-color);
                 text-shadow: 0 1px 2px rgba(0,0,0,.35); }
        .name { font-size: ${px(17)}; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .db { font-size: ${px(14)}; opacity: .9; font-variant-numeric: tabular-nums; font-weight: 600; }
        .meter { position: absolute; left: ${px(12)}; right: ${px(12)}; bottom: ${px(10)}; height: ${px(12)}; border-radius: ${px(6)};
                 background: rgba(0,0,0,.35); overflow: hidden; pointer-events: none; }
        .meter .bar { position: absolute; inset: 0 auto 0 0; width: 0;
                      background: linear-gradient(90deg, var(--success-color, #2e9e4f) 0%,
                        var(--success-color, #2e9e4f) 70%, var(--warning-color, #f0a020) 85%, var(--error-color, #d33) 100%);
                      background-size: var(--mw, 100px) 100%; transition: width 80ms linear; }
        .meter .peak { position: absolute; top: 0; bottom: 0; width: 3px; margin-left: -1px; background: #fff; opacity: 0; }
        .unavail { opacity: .45; pointer-events: none; }
      </style>
      <ha-card>
        ${this._config.title ? `<div class="title"></div>` : ""}
        <div class="rows"></div>
      </ha-card>`;
    const root = this.shadowRoot;
    if (this._config.title) root.querySelector(".title").textContent = this._config.title;
    const rows = root.querySelector(".rows");
    this._rows = this._config.channels.map((c, i) => {
      const row = document.createElement("div");
      row.className = "row";
      row.innerHTML = `
        <button class="onoff"><ha-icon></ha-icon><span class="st"></span></button>
        <button class="step minus" aria-label="Leiser">&minus;</button>
        <div class="fader">
          <div class="fill"></div><div class="knob"></div>
          <div class="label"><span class="name"></span><span class="db"></span></div>
          ${c.meter ? `<div class="meter"><div class="bar"></div><div class="peak"></div></div>` : ""}
        </div>
        <button class="step plus" aria-label="Lauter">+</button>`;
      rows.appendChild(row);
      const el = {
        row, onoff: row.querySelector(".onoff"), icon: row.querySelector("ha-icon"), st: row.querySelector(".st"),
        fader: row.querySelector(".fader"), fill: row.querySelector(".fill"), knob: row.querySelector(".knob"),
        name: row.querySelector(".name"), db: row.querySelector(".db"),
        bar: row.querySelector(".meter .bar"), peak: row.querySelector(".meter .peak"),
      };
      el.icon.setAttribute("icon", c.icon);
      el.name.textContent = c.name;
      el.onoff.addEventListener("click", () => this._toggleMute(i));
      row.querySelector(".minus").addEventListener("click", () => this._nudge(i, -1));
      row.querySelector(".plus").addEventListener("click", () => this._nudge(i, +1));
      this._bindFader(i, el.fader);
      return el;
    });
  }

  _bindFader(i, fader) {
    const valueAt = (ev) => {
      const r = fader.getBoundingClientRect();
      const c = this._config.channels[i];
      const x = sclamp((ev.clientX - r.left) / r.width, 0, 1);
      return Math.round((c.min + x * (c.max - c.min)) * 2) / 2;   // 0,5-dB-Raster
    };
    fader.addEventListener("pointerdown", (ev) => {
      if (!this._v[i] && this._v[i] !== 0) return;
      fader.setPointerCapture(ev.pointerId);
      this._drag = i;
      this._set(i, valueAt(ev), false);
    });
    fader.addEventListener("pointermove", (ev) => {
      if (this._drag !== i) return;
      this._set(i, valueAt(ev), false);
    });
    const end = (ev) => {
      if (this._drag !== i) return;
      this._drag = null;
      this._set(i, valueAt(ev), true);
    };
    fader.addEventListener("pointerup", end);
    fader.addEventListener("pointercancel", () => { this._drag = null; this._flush(i); });
  }

  // ------------------------------------------------------------ Bedienung
  _set(i, v, final) {
    const c = this._config.channels[i];
    v = sclamp(v, c.min, c.max);
    this._v[i] = v;
    this._hold[i] = Date.now() + S_HOLD;
    this._pending = this._pending || {};
    this._pending[i] = v;
    this._renderRow(i);
    const now = Date.now();
    if (final || !this._lastSend || now - this._lastSend >= S_SEND_INTERVAL) this._flush();
    else if (!this._timer) this._timer = setTimeout(() => this._flush(), S_SEND_INTERVAL - (now - this._lastSend));
  }

  _flush() {
    clearTimeout(this._timer);
    this._timer = null;
    this._lastSend = Date.now();
    if (!this._hass || !this._pending) return;
    for (const [i, v] of Object.entries(this._pending)) {
      for (const id of this._config.channels[i].gains) {
        this._hass.callService(id.split(".")[0] === "input_number" ? "input_number" : "number", "set_value", { entity_id: id, value: v });
      }
    }
    this._pending = null;
  }

  _nudge(i, dir) {
    if (this._v[i] === null) return;
    this._set(i, this._v[i] + dir * this._config.step, true);
  }

  _toggleMute(i) {
    const ids = this._config.channels[i].mutes;
    if (!ids.length || !this._hass) return;
    const muted = this._isMuted(i);
    this._muteHold = this._muteHold || [];
    this._muteHold[i] = { until: Date.now() + S_HOLD, muted: !muted };
    this._hass.callService("switch", muted ? "turn_off" : "turn_on", { entity_id: ids });
    this._renderRow(i);
  }

  // ------------------------------------------------------------ Darstellung
  _update() {
    if (!this._rows) return;
    const now = Date.now();
    this._config.channels.forEach((c, i) => {
      if (this._drag === i || now < (this._hold[i] || 0)) return;
      const v = parseFloat(this._hass.states[c.gains[0]]?.state);
      this._v[i] = Number.isFinite(v) ? v : null;
    });
    this._config.channels.forEach((_c, i) => this._renderRow(i));
  }

  _isMuted(i) {
    const h = this._muteHold && this._muteHold[i];
    if (h && Date.now() < h.until) return h.muted;
    const ids = this._config.channels[i].mutes;
    // als stumm gilt der Kanal, sobald alle zugehörigen Mutes aktiv sind
    return ids.length ? ids.every((id) => this._hass?.states[id]?.state === "on") : false;
  }

  _renderRow(i) {
    const el = this._rows[i], c = this._config.channels[i], v = this._v[i];
    const muted = this._isMuted(i);
    el.onoff.classList.toggle("off", muted);
    el.st.textContent = muted ? "AUS" : "AN";
    el.fader.classList.toggle("muted", muted);
    el.row.classList.toggle("unavail", v === null);
    const x = v === null ? 0 : sclamp((v - c.min) / (c.max - c.min), 0, 1);
    el.fill.style.width = `${x * 100}%`;
    el.knob.style.left = `${x * 100}%`;
    el.db.textContent = v === null ? "\u2013" : `${v > 0 ? "+" : v < 0 ? "\u2212" : ""}${Math.abs(v).toFixed(1).replace(".", ",")} dB`;
  }

  _renderMeters() {
    this._config.channels.forEach((c, i) => {
      const el = this._rows[i];
      if (!el.bar) return;
      const l = this._lvl[i];
      const w = el.bar.parentElement.clientWidth;
      el.bar.style.setProperty("--mw", `${w}px`);
      const pos = (db) => (db === null || db <= M_MIN ? 0 : sclamp((db - M_MIN) / (M_MAX - M_MIN), 0, 1));
      el.bar.style.width = `${pos(l.db) * 100}%`;
      const p = pos(l.peak);
      el.peak.style.left = `${p * 100}%`;
      el.peak.style.opacity = p > 0 ? "0.9" : "0";
    });
  }
}

if (!customElements.get("work-integra-strip-card")) {
  customElements.define("work-integra-strip-card", WorkIntegraStripCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "work-integra-strip-card",
    name: "Work Pro Integra – Kanalzüge",
    description: "Fader mit Live-Pegel, Stumm-Taste und Leiser/Lauter für Endnutzer",
  });
  console.info(`%c WORK-INTEGRA-STRIP-CARD %c ${STRIP_VERSION} `, "background:#2ee6d6;color:#000", "");
}
