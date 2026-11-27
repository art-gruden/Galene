// Сонограмма с навигацией: клик — перемотка, перетаскивание — выбор фрагмента (начало/конец),
// края выделения тянутся мышью, колесо — масштаб, Shift+колесо / средняя кнопка — сдвиг,
// двойной клик — сбросить выделение; снизу обзорная полоса всего файла.

export function formatTime(t, tenths = true) {
  if (!Number.isFinite(t)) return '–';
  t = Math.max(0, t);
  const h = Math.floor(t / 3600);
  const m = Math.floor((t % 3600) / 60);
  const s = t % 60;
  const sec = tenths ? s.toFixed(1).padStart(4, '0') : String(Math.floor(s)).padStart(2, '0');
  return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${sec}` : `${String(m).padStart(2, '0')}:${sec}`;
}

/** "90", "1:30", "1:02:03.5" → секунды; пустая строка → null; ошибка → NaN. */
export function parseTime(text) {
  const s = String(text ?? '').trim().replace(',', '.');
  if (!s) return null;
  if (!/^\d+(\.\d+)?(:\d+(\.\d+)?){0,2}$/.test(s)) return NaN;
  return s.split(':').reduce((acc, p) => acc * 60 + parseFloat(p), 0);
}

const RULER_H = 18;
const MINI_H = 26;
const STEPS = [0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200];
const FREQ_LABELS = [[8000, '8k'], [2000, '2k'], [500, '500'], [125, '125']];

export class SonogramView {
  /**
   * @param {HTMLElement} root  контейнер; внутри создаются два canvas
   * callbacks: onSeek(t), onRange(start, end)
   */
  constructor(root, { onSeek, onRange } = {}) {
    this.root = root;
    this.onSeek = onSeek || (() => {});
    this.onRange = onRange || (() => {});
    this.main = document.createElement('canvas');
    this.main.className = 'sono-main';
    this.mini = document.createElement('canvas');
    this.mini.className = 'sono-mini';
    root.append(this.main, this.mini);
    this.duration = 0;
    this.image = null;          // canvas / ImageBitmap со сонограммой на всю длительность
    this.status = '';           // текст поверх пустой сонограммы ("считаю…", ошибка)
    this.vs = 0; this.ve = 1;   // видимое окно, сек
    this.start = 0; this.end = 0;
    this.playhead = 0;
    this._drag = null;
    this._raf = 0;
    this._bindEvents();
    this._ro = new ResizeObserver(() => this._resize());
    this._ro.observe(root);
    this._resize();
  }

  // ---- данные ---------------------------------------------------------
  setItem({ duration, image, start, end, status }) {
    this.duration = duration || 0;
    this.image = image || null;
    this.status = status || '';
    this.start = start ?? 0;
    this.end = end ?? this.duration;
    this.playhead = this.start;
    this.fit();
  }
  setImage(image, status = '') { this.image = image; this.status = status; this.draw(); }
  setStatus(text) { this.status = text; this.draw(); }
  setRange(start, end) { this.start = start; this.end = end; this.draw(); }
  setPlayhead(t) {
    this.playhead = t;
    // при воспроизведении окно следует за указателем
    if (!this._drag && t > this.ve - (this.ve - this.vs) * 0.02 && this.ve < this.duration) {
      const w = this.ve - this.vs;
      this.vs = Math.min(t - w * 0.1, this.duration - w); this.ve = this.vs + w;
    } else if (!this._drag && t < this.vs && this.vs > 0) {
      const w = this.ve - this.vs;
      this.vs = Math.max(0, t - w * 0.1); this.ve = this.vs + w;
    }
    this.draw();
  }

  // ---- окно просмотра -------------------------------------------------
  fit() { this.vs = 0; this.ve = Math.max(this.duration, 0.1); this.draw(); }
  zoomToRange() {
    if (this.end > this.start) { this._setWindow(this.start - (this.end - this.start) * 0.05, this.end + (this.end - this.start) * 0.05); }
  }
  zoom(factor, anchor) {
    const a = anchor ?? (this.vs + this.ve) / 2;
    const w = (this.ve - this.vs) * factor;
    const k = (a - this.vs) / (this.ve - this.vs);
    this._setWindow(a - w * k, a - w * k + w);
  }
  pan(dt) { this._setWindow(this.vs + dt, this.ve + dt); }
  _setWindow(vs, ve) {
    const minW = 0.5;
    let w = Math.max(minW, Math.min(ve - vs, Math.max(this.duration, minW)));
    vs = Math.min(Math.max(0, vs), Math.max(0, this.duration - w));
    this.vs = vs; this.ve = vs + w;
    this.draw();
  }

  // ---- геометрия ------------------------------------------------------
  _resize() {
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(100, Math.floor(this.root.clientWidth));
    const specH = parseInt(getComputedStyle(this.root).getPropertyValue('--sono-h')) || 120;
    for (const [c, h] of [[this.main, RULER_H + specH], [this.mini, MINI_H]]) {
      c.style.width = `${w}px`; c.style.height = `${h}px`;
      c.width = Math.round(w * dpr); c.height = Math.round(h * dpr);
    }
    this.cssW = w; this.specH = specH; this.dpr = dpr;
    this.draw();
  }
  _x(t) { return ((t - this.vs) / (this.ve - this.vs)) * this.cssW; }
  _t(x) { return this.vs + (x / this.cssW) * (this.ve - this.vs); }

  // ---- рисование ------------------------------------------------------
  draw() {
    if (this._raf) return;
    this._raf = requestAnimationFrame(() => { this._raf = 0; this._draw(); });
  }

  _draw() {
    if (!this.cssW) return;
    const dpr = this.dpr;
    const css = getComputedStyle(this.root);
    const fg = css.getPropertyValue('--sono-fg').trim() || '#cfd3e6';
    const bg = css.getPropertyValue('--sono-bg').trim() || '#0b0b18';
    const accent = css.getPropertyValue('--sono-accent').trim() || '#4cc2ff';
    // --- main ---
    const c = this.main.getContext('2d');
    c.setTransform(dpr, 0, 0, dpr, 0, 0);
    c.fillStyle = bg; c.fillRect(0, 0, this.cssW, RULER_H + this.specH);
    const top = RULER_H, H = this.specH;
    if (this.image && this.duration > 0) {
      const iw = this.image.width; const ih = this.image.height;
      const pps = iw / this.duration;
      const sx0 = this.vs * pps; const sx1 = this.ve * pps;
      c.imageSmoothingEnabled = true;
      c.drawImage(this.image, sx0, 0, sx1 - sx0, ih, 0, top, this.cssW, H);
    } else if (this.status) {
      c.fillStyle = fg; c.font = '13px system-ui, sans-serif'; c.textAlign = 'center';
      c.fillText(this.status, this.cssW / 2, top + H / 2); c.textAlign = 'left';
    }
    // выделение: затемняем всё вне [start, end]
    const hasRange = this.duration > 0 && (this.start > 0.001 || this.end < this.duration - 0.001);
    if (hasRange) {
      c.fillStyle = 'rgba(0,0,0,0.55)';
      const xs = this._x(this.start); const xe = this._x(this.end);
      if (xs > 0) c.fillRect(0, top, Math.min(xs, this.cssW), H);
      if (xe < this.cssW) c.fillRect(Math.max(xe, 0), top, this.cssW - Math.max(xe, 0), H);
      c.fillStyle = accent;
      for (const x of [xs, xe]) if (x >= -2 && x <= this.cssW + 2) c.fillRect(x - 1, top, 2, H);
    }
    if (this._drag && this._drag.mode === 'select' && this._drag.moved) {
      const a = this._x(Math.min(this._drag.t0, this._drag.t1)); const b = this._x(Math.max(this._drag.t0, this._drag.t1));
      c.fillStyle = 'rgba(76,194,255,0.25)'; c.fillRect(a, top, b - a, H);
      c.fillStyle = accent; c.fillRect(a - 1, top, 2, H); c.fillRect(b - 1, top, 2, H);
    }
    // подписи частот
    c.fillStyle = 'rgba(255,255,255,0.55)'; c.font = '10px system-ui, sans-serif';
    for (const [f, label] of FREQ_LABELS) {
      const y = top + H * (1 - Math.log(f / 80) / Math.log(8000 / 80));
      c.fillText(label, 3, Math.min(top + H - 2, Math.max(top + 10, y)));
    }
    // линейка времени
    c.fillStyle = 'rgba(255,255,255,0.06)'; c.fillRect(0, 0, this.cssW, RULER_H);
    const span = this.ve - this.vs;
    const step = STEPS.find((s) => (s / span) * this.cssW >= 70) || STEPS[STEPS.length - 1];
    c.fillStyle = fg; c.font = '10px system-ui, sans-serif'; c.textAlign = 'left';
    for (let t = Math.ceil(this.vs / step) * step; t <= this.ve + 1e-6; t += step) {
      const x = Math.round(this._x(t)) + 0.5;
      c.fillRect(x, RULER_H - 5, 1, 5);
      c.fillText(formatTime(t, step < 1), x + 3, 12);
    }
    // указатель воспроизведения
    if (this.duration > 0) {
      const xp = this._x(this.playhead);
      if (xp >= 0 && xp <= this.cssW) {
        c.fillStyle = '#ffffff'; c.fillRect(Math.round(xp) - 1, 0, 2, RULER_H + H);
        c.beginPath(); c.moveTo(xp - 5, 0); c.lineTo(xp + 5, 0); c.lineTo(xp, 7); c.closePath(); c.fill();
      }
    }
    // --- mini ---
    const m = this.mini.getContext('2d');
    m.setTransform(dpr, 0, 0, dpr, 0, 0);
    m.fillStyle = bg; m.fillRect(0, 0, this.cssW, MINI_H);
    if (this.image && this.duration > 0) {
      m.globalAlpha = 0.85; m.drawImage(this.image, 0, 0, this.image.width, this.image.height, 0, 0, this.cssW, MINI_H); m.globalAlpha = 1;
    }
    if (this.duration > 0) {
      const mx = (t) => (t / this.duration) * this.cssW;
      if (hasRange) {
        m.fillStyle = 'rgba(0,0,0,0.55)';
        m.fillRect(0, 0, mx(this.start), MINI_H); m.fillRect(mx(this.end), 0, this.cssW - mx(this.end), MINI_H);
      }
      m.strokeStyle = accent; m.lineWidth = 2;
      m.strokeRect(mx(this.vs) + 1, 1, Math.max(4, mx(this.ve) - mx(this.vs) - 2), MINI_H - 2);
      m.fillStyle = '#fff'; m.fillRect(mx(this.playhead) - 1, 0, 2, MINI_H);
    }
  }

  // ---- мышь -----------------------------------------------------------
  _pos(e, canvas) {
    const r = canvas.getBoundingClientRect();
    return e.clientX - r.left;
  }

  _bindEvents() {
    const main = this.main; const mini = this.mini;
    main.style.touchAction = 'none'; mini.style.touchAction = 'none';

    main.addEventListener('pointerdown', (e) => {
      if (!this.duration) return;
      main.setPointerCapture(e.pointerId);
      const x = this._pos(e, main); const t = this._t(x);
      const hasRange = this.start > 0.001 || this.end < this.duration - 0.001;
      if (e.button === 1 || e.shiftKey) {
        this._drag = { mode: 'pan', x0: x, vs0: this.vs, ve0: this.ve };
      } else if (hasRange && Math.abs(x - this._x(this.start)) <= 7) {
        this._drag = { mode: 'edge', which: 'start' };
      } else if (hasRange && Math.abs(x - this._x(this.end)) <= 7) {
        this._drag = { mode: 'edge', which: 'end' };
      } else {
        this._drag = { mode: 'select', x0: x, t0: t, t1: t, moved: false };
      }
      e.preventDefault();
    });
    main.addEventListener('pointermove', (e) => {
      const x = this._pos(e, main);
      const d = this._drag;
      if (!d) {
        const hasRange = this.start > 0.001 || this.end < this.duration - 0.001;
        const near = hasRange && (Math.abs(x - this._x(this.start)) <= 7 || Math.abs(x - this._x(this.end)) <= 7);
        main.style.cursor = near ? 'ew-resize' : 'crosshair';
        return;
      }
      const t = Math.min(Math.max(0, this._t(x)), this.duration);
      if (d.mode === 'pan') {
        const dt = ((d.x0 - x) / this.cssW) * (d.ve0 - d.vs0);
        this._setWindow(d.vs0 + dt, d.ve0 + dt);
      } else if (d.mode === 'edge') {
        if (d.which === 'start') this.start = Math.min(t, this.end - 0.1);
        else this.end = Math.max(t, this.start + 0.1);
        this.draw();
      } else {
        d.t1 = t;
        if (Math.abs(x - d.x0) > 4) d.moved = true;
        this.draw();
      }
    });
    const finish = (e) => {
      const d = this._drag; if (!d) return;
      this._drag = null;
      if (d.mode === 'select') {
        if (d.moved) {
          const a = Math.min(d.t0, d.t1); const b = Math.max(d.t0, d.t1);
          if (b - a >= 0.1) { this.start = a; this.end = b; this.onRange(a, b); }
        } else {
          this.onSeek(Math.min(Math.max(0, d.t0), this.duration));
        }
      } else if (d.mode === 'edge') {
        this.onRange(this.start, this.end);
      }
      this.draw();
    };
    main.addEventListener('pointerup', finish);
    main.addEventListener('pointercancel', () => { this._drag = null; this.draw(); });
    main.addEventListener('dblclick', () => {
      if (!this.duration) return;
      this.start = 0; this.end = this.duration; this.onRange(0, this.duration); this.draw();
    });
    main.addEventListener('wheel', (e) => {
      if (!this.duration) return;
      e.preventDefault();
      const x = this._pos(e, main);
      if (e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
        const d = e.shiftKey && Math.abs(e.deltaX) < Math.abs(e.deltaY) ? e.deltaY : e.deltaX;
        this.pan((d / this.cssW) * (this.ve - this.vs));
      } else {
        // плавно: колесо мыши (±100) ≈ ×1,16, тачпад шлёт много мелких событий
        const dy = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY;
        this.zoom(Math.exp(Math.max(-300, Math.min(300, dy)) * 0.0015), this._t(x));
      }
    }, { passive: false });

    // обзорная полоса: клик/перетаскивание центрирует окно
    const miniMove = (e) => {
      if (!this._miniDrag || !this.duration) return;
      const t = (this._pos(e, mini) / this.cssW) * this.duration;
      const w = this.ve - this.vs;
      this._setWindow(t - w / 2, t + w / 2);
    };
    mini.addEventListener('pointerdown', (e) => { mini.setPointerCapture(e.pointerId); this._miniDrag = true; miniMove(e); });
    mini.addEventListener('pointermove', miniMove);
    mini.addEventListener('pointerup', () => { this._miniDrag = false; });
    mini.addEventListener('pointercancel', () => { this._miniDrag = false; });
  }
}
