'use strict';
// Subject isolation editor (box, keep/remove brushes). Owner: Noodle.
// Talks to POST /api/isolate {uploadId, hints}. It never edits inspiration.js: it watches the
// Step 1 preview (status text, source name, canvas size) and polls previewURL() as a fallback.
(() => {
  const MAX_HINTS = 250; // per keep/drop list; must equal _MAX_HINT_POINTS in lib/reconstruct.py
  const R_MIN = 0.005;
  const R_MAX = 0.25;
  const APPLY_DELAY = 650;
  const HISTORY_MAX = 80;
  const TAP_PX = 5;
  const POLL_MS = 1200;
  const HELP = 'Drag a box around the person, paint green to keep and red to remove. Stays on this computer.';
  const OFFLINE = 'Can’t reach the local studio server. Check that simpFlow is still running, then try again.';

  const $ = id => document.getElementById(id);
  const clamp = (value, min, max) => Math.max(min, Math.min(max, value));
  const round4 = value => Math.round(value * 10000) / 10000;
  const blank = () => ({box: null, keep: [], drop: []});
  const clone = hints => ({
    box: hints.box ? [...hints.box] : null,
    keep: hints.keep.map(dab => [...dab]),
    drop: hints.drop.map(dab => [...dab])
  });
  const hasMarks = hints => Boolean(hints.box || hints.keep.length || hints.drop.length);
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

  const s = {
    active: false, url: '', token: 0, meshURL: '',
    uploadId: '', cutout: '', coverage: null, method: '', mode: 'auto',
    hints: blank(), history: [], rev: 0, appliedRev: -1,
    tool: 'box', radius: 0.03, view: 'cutout', autoApply: true,
    busy: false, busyText: '', queued: false, error: '', limitNote: false,
    aspect: 1, drag: null, hover: null, timer: 0, controller: null
  };
  let capabilityProbe = null, capValue = null;
  let mount, ui = {}, stage, sourceCanvas, layer, overlay, ctx, tint, cutoutImg, badge, frame = 0;

  /* ---------- markup ---------- */

  const icons = {
    box: '<path d="M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5"/>',
    keep: '<circle cx="12" cy="12" r="8"/><path d="M12 8v8M8 12h8"/>',
    drop: '<circle cx="12" cy="12" r="8"/><path d="M8 12h8"/>'
  };
  const toolButton = (tool, label, key) =>
    `<button type="button" class="isoTool" data-tool="${tool}" aria-pressed="false" title="${label} (${key})">` +
    `<svg class="isoIcon" viewBox="0 0 24 24" aria-hidden="true">${icons[tool]}</svg><span>${label}</span><kbd>${key}</kbd></button>`;

  function buildPanel() {
    mount = $('isolateMount');
    if (!mount) {
      // Fallback while the HTML mount is missing: sit right below the source group.
      const anchor = $('sourceError')?.closest('.group');
      if (!anchor) return false;
      mount = document.createElement('div');
      mount.id = 'isolateMount';
      anchor.after(mount);
    }
    mount.classList.add('group', 'isoPanel');
    mount.setAttribute('role', 'region');
    mount.setAttribute('aria-labelledby', 'isoTitle');
    mount.hidden = true;
    mount.innerHTML = `
      <div class="isoHead">
        <h3 class="isoTitle" id="isoTitle">Isolate subject</h3>
        <span class="isoChip" id="isoChip">Auto</span>
      </div>
      <p class="isoHelp">${HELP}</p>
      <div class="isoSeg" role="group" aria-label="Preview">
        <button type="button" data-view="original" aria-pressed="false" title="Show the original (V)">Original</button>
        <button type="button" data-view="cutout" aria-pressed="true" title="Show the cutout (V)">Cutout</button>
      </div>
      <div class="isoTools" role="toolbar" aria-label="Isolation tools">
        ${toolButton('box', 'Box', 'B')}${toolButton('keep', 'Keep', 'K')}${toolButton('drop', 'Remove', 'R')}
      </div>
      <div class="isoSize">
        <div class="line"><label for="isoSize">Brush size</label><code id="isoSizeVal"></code></div>
        <input type="range" id="isoSize" min="0" max="100" step="1" aria-describedby="isoSizeHint">
        <small id="isoSizeHint">Share of image width. Shortcut: [ and ]</small>
      </div>
      <div class="isoRow">
        <button type="button" id="isoUndo">Undo <kbd>Ctrl Z</kbd></button>
        <button type="button" id="isoReset">Reset to auto</button>
      </div>
      <button type="button" class="primary isoApply" id="isoApply">Apply</button>
      <label class="line isoAuto">Auto-apply after each stroke<input type="checkbox" id="isoAuto" role="switch" checked></label>
      <div class="isoReadout" role="status" aria-live="polite">
        <div class="isoStat"><span>Coverage</span><b id="isoCoverage">—</b></div>
        <div class="isoStat"><span>Method</span><b id="isoMethod">—</b></div>
        <p class="isoNote" id="isoNote"></p>
      </div>
      <div class="isoError" id="isoError" role="alert" hidden>
        <span id="isoErrorText"></span>
        <button type="button" class="btnSm" id="isoRetry">Try again</button>
      </div>`;
    ui = {
      chip: $('isoChip'), size: $('isoSize'), sizeVal: $('isoSizeVal'), undo: $('isoUndo'),
      reset: $('isoReset'), apply: $('isoApply'), auto: $('isoAuto'), coverage: $('isoCoverage'),
      method: $('isoMethod'), note: $('isoNote'), error: $('isoError'), errorText: $('isoErrorText'),
      retry: $('isoRetry'), tools: [...mount.querySelectorAll('[data-tool]')], views: [...mount.querySelectorAll('[data-view]')]
    };
    ui.tools.forEach(button => { button.onclick = () => setTool(button.dataset.tool); });
    ui.views.forEach(button => { button.onclick = () => setView(button.dataset.view); });
    ui.size.value = String(sizeToSlider(s.radius));
    ui.size.oninput = () => { s.radius = sliderToSize(Number(ui.size.value)); sync(); };
    ui.undo.onclick = undo;
    ui.reset.onclick = resetToAuto;
    ui.apply.onclick = () => run();
    ui.retry.onclick = () => { capabilityProbe = null; capValue = null; s.error = ''; run(); };
    ui.auto.onchange = () => {
      s.autoApply = ui.auto.checked;
      if (s.autoApply && dirty()) scheduleApply();
      sync();
    };
    return true;
  }

  function buildLayer() {
    sourceCanvas = $('sourceCanvas');
    stage = sourceCanvas?.parentElement;
    if (!stage) return false;
    layer = document.createElement('div');
    layer.className = 'isoLayer';
    layer.hidden = true;
    layer.innerHTML = '<div class="isoChecker"></div><img class="isoCutout" alt="" draggable="false">' +
      '<canvas class="isoOverlay" tabindex="0" role="img" aria-label="Isolation editor. Drag a box around the person, or paint with the keep and remove brushes."></canvas>';
    badge = document.createElement('div');
    badge.className = 'isoBadge';
    badge.hidden = true;
    badge.setAttribute('aria-hidden', 'true');
    badge.innerHTML = '<span class="isoBadgeText"></span><i class="isoBar"></i>';
    stage.append(layer, badge);
    cutoutImg = layer.querySelector('.isoCutout');
    overlay = layer.querySelector('.isoOverlay');
    ctx = overlay.getContext('2d');
    tint = document.createElement('canvas');
    bindPointer();
    return true;
  }

  /* ---------- watching the inspiration flow ---------- */

  function currentImageURL() {
    if (typeof inspiration === 'undefined') return '';
    let url = '';
    try { url = String(inspiration.previewURL() || ''); } catch { return ''; }
    if (!url.startsWith('blob:')) return '';
    // A mesh staged after the image keeps the old preview URL; hide until a new image arrives.
    const status = $('uploadStatus')?.textContent || '';
    if (/^(Mesh staged|Uploaded mesh)/.test(status)) s.meshURL = url;
    try { if (inspiration.getPendingMesh?.() || inspiration.getUpload?.()?.kind === 'mesh') s.meshURL = url; } catch { /* optional API */ }
    if (s.meshURL && s.meshURL !== url) s.meshURL = '';
    return s.meshURL === url ? '' : url;
  }

  function check() {
    const url = currentImageURL();
    if (url === s.url && s.active === Boolean(url)) return;
    if (url) activate(url);
    else deactivate();
  }

  let checkQueued = false;
  function queueCheck() {
    if (checkQueued) return;
    checkQueued = true;
    setTimeout(() => { checkQueued = false; check(); }, 0);
  }

  function watch() {
    const observer = new MutationObserver(queueCheck);
    ['uploadStatus', 'sourceName'].forEach(id => {
      const node = $(id);
      if (node) observer.observe(node, {childList: true, characterData: true, subtree: true});
    });
    if (sourceCanvas) observer.observe(sourceCanvas, {attributes: true, attributeFilter: ['width', 'height']});
    setInterval(() => { if (!document.hidden) check(); }, POLL_MS);
    if (window.ResizeObserver) {
      const resize = new ResizeObserver(layout);
      resize.observe(stage);
      resize.observe(sourceCanvas);
    }
    window.addEventListener('resize', layout);
    window.addEventListener('hashchange', () => requestAnimationFrame(layout));
  }

  /* ---------- lifecycle ---------- */

  function freshState(url) {
    Object.assign(s, {
      url, uploadId: '', cutout: '', coverage: null, method: '', mode: 'auto',
      hints: blank(), history: [], rev: 0, appliedRev: -1, busy: false, busyText: '',
      queued: false, error: '', limitNote: false, drag: null, hover: null, view: 'cutout'
    });
  }

  function stopWork() {
    clearTimeout(s.timer);
    s.controller?.abort();
    s.controller = null;
    s.token++;
  }

  function activate(url) {
    const hadCutout = Boolean(s.cutout);
    stopWork();
    freshState(url);
    capabilityProbe = null; // re-probe per image so a newly ready backend is picked up
    capValue = null;
    s.active = true;
    cutoutImg.removeAttribute('src');
    if (hadCutout) emit(null);
    show(true);
    layout();
    sync();
    run();
  }

  function deactivate() {
    const wasActive = s.active;
    stopWork();
    freshState('');
    s.active = false;
    if (cutoutImg) cutoutImg.removeAttribute('src');
    show(false);
    if (wasActive) emit(null);
  }

  function show(on) {
    mount.hidden = !on;
    layer.hidden = !on;
    badge.hidden = !on;
  }

  function emit(detail) {
    window.dispatchEvent(new CustomEvent('simpflow:cutout', {detail}));
  }

  /* ---------- backend ---------- */

  function capability() {
    if (!capabilityProbe) {
      capabilityProbe = (async () => {
        try {
          const response = await fetch('/api/studio', {cache: 'no-store'});
          const data = await response.json();
          const info = data?.isolate ?? data?.capabilities?.isolate;
          if (info && typeof info === 'object') {
            capValue = {available: info.available !== false, method: String(info.method || '')};
            return capValue;
          }
        } catch { /* fall through to unknown */ }
        capValue = null;
        return null; // unknown: try the endpoint and read its answer
      })();
    }
    return capabilityProbe;
  }

  async function uploadImage() {
    let asset;
    try {
      asset = await inspiration.ensureUploaded();
    } catch (error) {
      throw new Error('Couldn’t prepare the image: ' + (error?.message || 'the upload failed.'));
    }
    const id = asset && (asset.assetId || asset.id);
    if (!id) throw new Error('Couldn’t prepare the image. Choose it again.');
    return id;
  }

  function explain(status, data) {
    const message = typeof data?.error === 'string' ? data.error.trim().slice(0, 220) : '';
    if (status === 404 && !message) return 'Subject isolation isn’t installed on this studio yet. Try again once it has been updated.';
    if (status === 404) return message + ' Choose the image again if this keeps happening.';
    if (status === 400) return message ? 'The studio couldn’t use these marks: ' + message : 'The studio couldn’t use these marks. Undo the last change and try again.';
    if (status === 503) return 'Subject isolation isn’t ready on this studio yet. Try again in a moment.';
    if (status === 413) return 'This image is too large to isolate. Try a smaller one.';
    if (status >= 500) return message ? 'Isolation failed: ' + message : 'Isolation failed on the studio. Try again, or adjust the box and strokes.';
    return 'The studio sent back no cutout. Try again.';
  }

  // stamp() keeps each list at MAX_HINTS; the slice is a last guard so the server never rejects.
  function payload() {
    if (!hasMarks(s.hints)) return null;
    const out = clone(s.hints);
    out.keep = out.keep.slice(0, MAX_HINTS);
    out.drop = out.drop.slice(0, MAX_HINTS);
    return out;
  }

  function dirty() {
    return s.rev !== s.appliedRev;
  }

  // Run isolation with the latest hints. Calls made while busy are queued and coalesced.
  async function run() {
    if (!s.active) return;
    if (s.busy) { s.queued = true; return; }
    clearTimeout(s.timer);
    const token = s.token;
    let sent = null;
    s.busy = true;
    s.queued = false;
    s.error = '';
    s.busyText = 'Checking the studio…';
    sync();
    try {
      const cap = await capability();
      if (token !== s.token) return;
      if (cap && !cap.available) return;
      if (!s.uploadId) {
        s.busyText = 'Preparing the image…';
        sync();
        const id = await uploadImage();
        if (token !== s.token) return;
        s.uploadId = id;
      }
      sent = s.rev;
      const hints = payload();
      s.busyText = hints ? 'Applying your marks…' : 'Finding the subject…';
      sync();
      s.controller = new AbortController();
      let response;
      try {
        response = await fetch('/api/isolate', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({uploadId: s.uploadId, hints}),
          signal: s.controller.signal
        });
      } catch (error) {
        if (error?.name === 'AbortError') return;
        throw new Error(OFFLINE);
      }
      const data = await response.json().catch(() => null);
      if (token !== s.token) return;
      if (!response.ok || typeof data?.cutout !== 'string' || !data.cutout.startsWith('data:image/')) {
        throw new Error(explain(response.ok ? 0 : response.status, data));
      }
      s.appliedRev = sent;
      s.cutout = data.cutout;
      s.coverage = Number(data.coverage);
      s.method = String(data.method || '');
      s.mode = hints ? 'guided' : 'auto';
      cutoutImg.src = s.cutout;
      emit({uploadId: data.uploadId || s.uploadId, url: s.cutout, coverage: s.coverage});
    } catch (error) {
      if (token !== s.token) return;
      s.error = error?.message || 'Something went wrong while isolating. Try again.';
    } finally {
      if (token === s.token) {
        s.busy = false;
        s.controller = null;
        const again = sent !== null && !s.error && dirty() && (s.queued || s.autoApply);
        s.queued = false;
        if (again) scheduleApply(80);
        sync();
      }
    }
  }

  function scheduleApply(delay = APPLY_DELAY) {
    clearTimeout(s.timer);
    s.timer = setTimeout(run, delay);
  }

  /* ---------- editing ---------- */

  function commit(before) {
    if (same(before, s.hints)) return;
    s.history.push(before);
    if (s.history.length > HISTORY_MAX) s.history.shift();
    s.rev++;
    s.error = '';
    if (s.autoApply) scheduleApply();
    sync();
  }

  function undo() {
    if (!s.active || !s.history.length) return;
    if (s.drag) cancelDrag();
    s.hints = s.history.pop();
    s.rev++;
    s.limitNote = false;
    if (s.autoApply) scheduleApply();
    sync();
  }

  function resetToAuto() {
    if (!s.active) return Promise.resolve();
    if (s.drag) cancelDrag();
    if (hasMarks(s.hints)) {
      s.history.push(clone(s.hints));
      s.hints = blank();
      s.rev++;
    }
    s.limitNote = false;
    return run();
  }

  function setTool(tool) {
    if (!(tool in icons)) return;
    s.tool = tool;
    sync();
  }

  function setView(view) {
    s.view = view === 'original' ? 'original' : 'cutout';
    sync();
  }

  function sizeToSlider(r) {
    return Math.round(100 * Math.log(r / R_MIN) / Math.log(R_MAX / R_MIN));
  }

  function sliderToSize(value) {
    return round4(R_MIN * (R_MAX / R_MIN) ** (clamp(value, 0, 100) / 100));
  }

  function nudgeSize(factor) {
    s.radius = round4(clamp(s.radius * factor, R_MIN, R_MAX));
    ui.size.value = String(sizeToSlider(s.radius));
    sync();
  }

  // Distance in image-width units, so a dab's radius means the same thing on x and y.
  function gap(ax, ay, bx, by) {
    return Math.hypot(ax - bx, (ay - by) * s.aspect);
  }

  function stamp(kind, x, y) {
    const list = s.hints[kind];
    const other = s.hints[kind === 'keep' ? 'drop' : 'keep'];
    const r = s.radius;
    // Painting over the other colour replaces it.
    for (let i = other.length - 1; i >= 0; i--) {
      if (gap(other[i][0], other[i][1], x, y) < r) other.splice(i, 1);
    }
    if (list.some(dab => gap(dab[0], dab[1], x, y) + r <= dab[2] + 1e-4)) return;
    list.push([round4(x), round4(y), round4(r)]);
    while (list.length > MAX_HINTS) {
      s.limitNote = true;
      if (!mergeClosest(list)) { list.pop(); break; }
    }
  }

  // Replace the pair whose enclosing circle grows least; refuse if it would exceed R_MAX.
  function mergeClosest(list) {
    let best = null;
    for (let i = 0; i < list.length; i++) {
      for (let j = i + 1; j < list.length; j++) {
        const [xi, yi, ri] = list[i], [xj, yj, rj] = list[j];
        const d = gap(xi, yi, xj, yj);
        const R = Math.max(ri, rj, (d + ri + rj) / 2);
        const growth = R - Math.max(ri, rj);
        if (!best || growth < best.growth) best = {i, j, d, R, growth};
      }
    }
    if (!best || best.R > R_MAX) return false;
    const [xi, yi, ri] = list[best.i], [xj, yj, rj] = list[best.j];
    let merged;
    if (best.d + rj <= ri) merged = list[best.i];
    else if (best.d + ri <= rj) merged = list[best.j];
    else {
      const t = (best.R - ri) / best.d;
      merged = [round4(xi + (xj - xi) * t), round4(yi + (yj - yi) * t), round4(best.R)];
    }
    list[best.i] = merged;
    list.splice(best.j, 1);
    return true;
  }

  function strokeTo(point) {
    const drag = s.drag;
    const step = Math.max(s.radius * 0.7, 0.002); // spacing stays below the radius
    const {x, y} = drag.last;
    const dist = gap(point.x, point.y, x, y);
    if (dist < step) return;
    const n = Math.floor(dist / step);
    for (let i = 1; i <= n; i++) {
      const t = (i * step) / dist;
      stamp(drag.tool, x + (point.x - x) * t, y + (point.y - y) * t);
    }
    const t = (n * step) / dist;
    drag.last = {x: x + (point.x - x) * t, y: y + (point.y - y) * t};
  }

  function boxFrom(a, b) {
    return [Math.min(a.x, b.x), Math.min(a.y, b.y), Math.max(a.x, b.x), Math.max(a.y, b.y)].map(round4);
  }

  /* ---------- pointer input ---------- */

  function toImage(event) {
    const rect = overlay.getBoundingClientRect();
    return {
      x: clamp((event.clientX - rect.left) / (rect.width || 1), 0, 1),
      y: clamp((event.clientY - rect.top) / (rect.height || 1), 0, 1)
    };
  }

  // A tap with the box tool still samples a colour, like the plain reference canvas does.
  function forwardPick(event) {
    sourceCanvas.dispatchEvent(new MouseEvent('click', {clientX: event.clientX, clientY: event.clientY, bubbles: true}));
  }

  function cancelDrag() {
    if (!s.drag) return;
    s.hints = s.drag.before;
    s.drag = null;
    draw();
  }

  function bindPointer() {
    overlay.addEventListener('pointerdown', event => {
      if (!s.active || !event.isPrimary || event.button > 0 && !(event.pointerType === 'pen' && event.button === 5)) return;
      event.preventDefault();
      overlay.focus({preventScroll: true});
      overlay.setPointerCapture(event.pointerId);
      const point = toImage(event);
      const tool = event.pointerType === 'pen' && event.buttons & 32 ? 'drop' : s.tool;
      s.drag = {id: event.pointerId, tool, start: point, cur: point, last: point, x: event.clientX, y: event.clientY, moved: false, before: clone(s.hints)};
      if (tool !== 'box') stamp(tool, point.x, point.y);
      s.hover = point;
      queueDraw();
    });

    overlay.addEventListener('pointermove', event => {
      const drag = s.drag;
      s.hover = toImage(event);
      if (drag && drag.id === event.pointerId) {
        if (Math.hypot(event.clientX - drag.x, event.clientY - drag.y) > TAP_PX) drag.moved = true;
        const samples = event.getCoalescedEvents?.() || [event];
        for (const sample of samples.length ? samples : [event]) {
          const point = toImage(sample);
          if (drag.tool === 'box') drag.cur = point;
          else strokeTo(point);
        }
      }
      queueDraw();
    });

    const finish = event => {
      const drag = s.drag;
      if (!drag || drag.id !== event.pointerId) return;
      s.drag = null;
      if (event.type === 'pointercancel') { s.hints = drag.before; queueDraw(); return; }
      if (drag.tool === 'box') {
        const box = boxFrom(drag.start, toImage(event));
        if (drag.moved && box[2] - box[0] >= 0.01 && box[3] - box[1] >= 0.01) s.hints.box = box;
        else if (!drag.moved) forwardPick(event);
      } else {
        strokeTo(toImage(event));
      }
      commit(drag.before);
      queueDraw();
    };
    overlay.addEventListener('pointerup', finish);
    overlay.addEventListener('pointercancel', finish);
    overlay.addEventListener('pointerleave', event => {
      if (!s.drag && event.pointerType !== 'touch') { s.hover = null; queueDraw(); }
    });
  }

  /* ---------- keyboard ---------- */

  function typingIn(target) {
    if (!target) return false;
    if (target.isContentEditable || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT') return true;
    return target.tagName === 'INPUT' && !['range', 'checkbox', 'radio', 'button', 'color'].includes(target.type);
  }

  function onKey(event) {
    if (!s.active || event.defaultPrevented || $('inspiration')?.hidden) return;
    if (document.querySelector('dialog[open]') || typingIn(event.target)) return;
    const key = event.key.toLowerCase();
    if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && key === 'z') {
      event.preventDefault();
      undo();
      return;
    }
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const actions = {
      b: () => setTool('box'), k: () => setTool('keep'), r: () => setTool('drop'),
      v: () => setView(s.view === 'cutout' ? 'original' : 'cutout'),
      '[': () => nudgeSize(0.8), ']': () => nudgeSize(1.25),
      escape: () => s.drag && cancelDrag()
    };
    if (!actions[key]) return;
    if (key === 'escape' && !s.drag) return;
    event.preventDefault();
    actions[key]();
  }

  /* ---------- drawing ---------- */

  function layout() {
    if (!layer || layer.hidden || !sourceCanvas) return;
    const w = sourceCanvas.offsetWidth, h = sourceCanvas.offsetHeight;
    if (!w || !h) return;
    layer.style.left = sourceCanvas.offsetLeft + 'px';
    layer.style.top = sourceCanvas.offsetTop + 'px';
    layer.style.width = w + 'px';
    layer.style.height = h + 'px';
    const dpr = window.devicePixelRatio || 1;
    const bw = Math.max(1, Math.round(w * dpr)), bh = Math.max(1, Math.round(h * dpr));
    if (overlay.width !== bw || overlay.height !== bh) {
      overlay.width = tint.width = bw;
      overlay.height = tint.height = bh;
    }
    s.aspect = sourceCanvas.width && sourceCanvas.height ? sourceCanvas.height / sourceCanvas.width : h / w;
    draw();
  }

  function queueDraw() {
    if (!frame) frame = requestAnimationFrame(draw);
  }

  function paintDabs(list, color, hatch, W, H, px) {
    if (!list.length) return;
    const t = tint.getContext('2d');
    t.globalCompositeOperation = 'source-over';
    t.clearRect(0, 0, W, H);
    t.fillStyle = color;
    t.beginPath();
    for (const [x, y, r] of list) {
      t.moveTo(x * W + r * W, y * H);
      t.arc(x * W, y * H, r * W, 0, Math.PI * 2);
    }
    t.fill();
    if (hatch) {
      // Stripes keep Remove readable without relying on colour alone.
      t.globalCompositeOperation = 'destination-out';
      t.strokeStyle = '#000';
      t.lineWidth = 3 * px;
      t.beginPath();
      for (let d = -H; d < W; d += 10 * px) { t.moveTo(d, 0); t.lineTo(d + H, H); }
      t.stroke();
    }
    ctx.globalAlpha = 0.5;
    ctx.drawImage(tint, 0, 0);
    ctx.globalAlpha = 1;
  }

  function drawBox(box, color, W, H, px) {
    const [x0, y0, x1, y1] = [box[0] * W, box[1] * H, box[2] * W, box[3] * H];
    const w = x1 - x0, h = y1 - y0;
    ctx.fillStyle = 'rgba(8, 9, 14, 0.5)';
    ctx.beginPath();
    ctx.rect(0, 0, W, H);
    ctx.rect(x0, y0, w, h);
    ctx.fill('evenodd');
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.25 * px;
    ctx.setLineDash([6 * px, 4 * px]);
    ctx.strokeRect(x0, y0, w, h);
    ctx.setLineDash([]);
    // Art-deco stepped corners: a heavy bracket with a thin inner echo.
    const corner = (L, inset, width) => {
      ctx.lineWidth = width;
      ctx.beginPath();
      for (const [cx, cy, sx, sy] of [[x0, y0, 1, 1], [x1, y0, -1, 1], [x1, y1, -1, -1], [x0, y1, 1, -1]]) {
        const ox = cx + sx * inset, oy = cy + sy * inset;
        ctx.moveTo(ox, oy + sy * L);
        ctx.lineTo(ox, oy);
        ctx.lineTo(ox + sx * L, oy);
      }
      ctx.stroke();
    };
    const L = Math.min(20 * px, w / 3, h / 3);
    corner(L, 0, 3 * px);
    corner(L * 0.55, 5 * px, 1.25 * px);
  }

  function draw() {
    frame = 0;
    if (!ctx || !layer || layer.hidden) return;
    const W = overlay.width, H = overlay.height;
    const px = window.devicePixelRatio || 1;
    ctx.clearRect(0, 0, W, H);
    const css = getComputedStyle(layer);
    const color = name => css.getPropertyValue(name).trim();
    const ok = color('--ok') || '#61d590', bad = color('--bad') || '#f7768e', accent = color('--accent') || '#ff9e64';
    paintDabs(s.hints.keep, ok, false, W, H, px);
    paintDabs(s.hints.drop, bad, true, W, H, px);
    const drag = s.drag;
    const box = drag?.tool === 'box' && drag.moved ? boxFrom(drag.start, drag.cur) : s.hints.box;
    if (box) drawBox(box, accent, W, H, px);
    if (s.hover && s.tool !== 'box' && (!drag || drag.tool !== 'box')) {
      const tool = drag?.tool || s.tool;
      const [x, y, r] = [s.hover.x * W, s.hover.y * H, s.radius * W];
      ctx.lineWidth = 3 * px;
      ctx.strokeStyle = 'rgba(0, 0, 0, 0.55)';
      ctx.beginPath();
      ctx.arc(x, y, r, 0, Math.PI * 2);
      ctx.stroke();
      ctx.lineWidth = 1.5 * px;
      ctx.strokeStyle = tool === 'keep' ? ok : bad;
      ctx.stroke();
    }
  }

  /* ---------- UI state ---------- */

  function coverageText() {
    if (!Number.isFinite(s.coverage)) return '—';
    const pct = s.coverage <= 1 ? s.coverage * 100 : s.coverage;
    return (pct < 10 ? pct.toFixed(1) : Math.round(pct)) + '%';
  }

  function chipState(unavailable) {
    if (unavailable) return ['off', 'Unavailable'];
    if (s.busy) return ['busy', 'Working…'];
    if (s.error) return ['error', 'Needs attention'];
    if (!s.cutout) return ['idle', 'Waiting'];
    if (dirty()) return ['dirty', s.autoApply ? 'Updating…' : 'Unapplied edits'];
    return s.mode === 'guided' ? ['ok', 'Guided'] : ['ok', 'Auto'];
  }

  function noteText(unavailable) {
    if (unavailable) return 'Subject isolation isn’t available on this studio yet. The full image will be used as is.';
    if (s.busy) return s.busyText;
    if (s.limitNote) return `Lots of marks: nearby dabs were merged to stay under the ${MAX_HINTS} limit.`;
    if (dirty() && !s.autoApply && s.cutout) return 'Press Apply to update the cutout.';
    const pct = s.coverage <= 1 ? s.coverage * 100 : s.coverage;
    if (s.cutout && pct < 2) return 'Almost nothing was kept. Drag a box around the person.';
    if (s.cutout && pct > 92) return 'Most of the frame was kept. Paint red over the background.';
    if (s.cutout) return 'Check the edges in Cutout view. Paint over any spots that are wrong.';
    return '';
  }

  function sync() {
    if (!mount || !s.active) return;
    const unavailable = Boolean(capValue && !capValue.available);
    const view = s.cutout ? s.view : 'original';
    const [state, label] = chipState(unavailable);
    ui.chip.dataset.state = state;
    ui.chip.textContent = label;
    ui.tools.forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset.tool === s.tool));
      button.disabled = unavailable;
    });
    ui.views.forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset.view === view));
      button.disabled = !s.cutout;
    });
    ui.sizeVal.textContent = (s.radius * 100).toFixed(s.radius < 0.1 ? 1 : 0) + '%';
    ui.size.disabled = unavailable;
    ui.undo.disabled = unavailable || !s.history.length;
    ui.reset.disabled = unavailable || (!hasMarks(s.hints) && s.mode === 'auto' && !dirty());
    ui.apply.disabled = unavailable || s.busy || (!dirty() && !s.error);
    ui.apply.textContent = s.busy ? 'Working…' : 'Apply';
    ui.coverage.textContent = coverageText();
    ui.method.textContent = s.method || capValue?.method || '—';
    ui.note.textContent = noteText(unavailable);
    ui.errorText.textContent = s.error;
    ui.error.hidden = !s.error;
    mount.setAttribute('aria-busy', String(s.busy));

    layer.dataset.view = view;
    layer.dataset.tool = s.tool;
    layer.classList.toggle('isBusy', s.busy);
    layer.classList.toggle('isOff', unavailable);
    badge.classList.toggle('isBusy', s.busy);
    badge.classList.toggle('isError', Boolean(s.error) && !s.busy);
    badge.querySelector('.isoBadgeText').textContent = s.busy
      ? s.busyText
      : s.error ? 'Isolation needs attention · see panel'
        : unavailable ? 'Original · isolation unavailable'
          : view === 'cutout' ? 'Cutout · ' + coverageText() : 'Original';
    queueDraw();
  }

  /* ---------- public API ---------- */

  window.isolate = {
    cutoutURL: () => s.cutout || null,
    reset: resetToAuto,
    // For app.js: call after inspiration changes to skip waiting for the observer.
    refresh: check,
    getHints: payload,
    isActive: () => s.active
  };

  function init() {
    if (!buildLayer() || !buildPanel()) return;
    document.addEventListener('keydown', onKey);
    watch();
    check();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, {once: true});
  else init();
})();
