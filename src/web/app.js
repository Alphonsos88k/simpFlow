'use strict';

const $ = id => document.getElementById(id);
const steps = ['inspiration', 'direction', 'studio'];
const links = [...document.querySelectorAll('#steps a')];
const prefs = $('preferences');
const zoom = $('zoom');
const hexRe = /^#[0-9a-f]{6}$/i;
const bareHexRe = /^[0-9a-f]{6}$/i;
const STYLE_CATEGORIES = ['Studio', 'Stylized', 'Sculpture & Craft', 'Cinematic & Sci-Fi', 'Custom'];
const RES_PRESETS = {
  '512': [512, 512],
  '864': [864, 864],
  '1024': [1024, 1024],
  '1920x1080': [1920, 1080],
  '1080x1920': [1080, 1920],
  '2048x2048': [2048, 2048],
  '2560x1440': [2560, 1440],
  '3840x2160': [3840, 2160],
  '2160x3840': [2160, 3840],
  '4096x4096': [4096, 4096]
};
const QUALITY_PRESETS = {
  draft: {samples: 10, maxBounces: 4, adaptiveThreshold: 0.05, sharpen: 0},
  balanced: {samples: 32, maxBounces: 6, adaptiveThreshold: 0.02, sharpen: 0.1},
  high: {samples: 64, maxBounces: 8, adaptiveThreshold: 0.01, sharpen: 0.2},
  ultra: {samples: 128, maxBounces: 12, adaptiveThreshold: 0.005, sharpen: 0.25}
};

let snapshot, approved, timer, draftBaseline, lastStylesSig;
let currentStep = 'inspiration';
let ready = false;
let setupInitialized = false;
let offline = false;
let saving = false;

// Courier cap (Creative direction → Accessories). The switch follows the active 3D source:
// the built-in courier uses the Settings default; uploaded sources start with the cap off
// unless the user explicitly switched it on for that source kind this session.
const UPLOADED_SOURCES = new Set(['image_sculpt', 'mesh_import', 'ai_endpoint']);
const capChoice = {};
let capSourceMode = null;

function capDefaultFor(sourceMode) {
  if (Object.hasOwn(capChoice, sourceMode)) return capChoice[sourceMode];
  if (UPLOADED_SOURCES.has(sourceMode)) return false;
  return Boolean(snapshot?.settings?.equipped);
}

function applyCapForSource(sourceMode) {
  capSourceMode = sourceMode;
  $('equipped').checked = capDefaultFor(sourceMode);
}

// Re-evaluate the cap only when the active source kind actually changes.
function syncCapToSource() {
  const sourceMode = $('sourceMode').value;
  if (sourceMode !== capSourceMode) applyCapForSource(sourceMode);
}

function syncCapUI() {
  const on = $('equipped').checked;
  const uploaded = UPLOADED_SOURCES.has($('sourceMode').value);
  $('equipped').disabled = !ready;
  $('capSocket').disabled = !ready || !on;
  $('capAccessory').classList.toggle('isOff', !on);
  $('capSourceNote').hidden = on || !uploaded;
  const socket = $('capSocket').selectedOptions[0]?.textContent || '';
  $('capSummary').textContent = on ? 'On · ' + socket : 'Off';
}

// Keep service errors readable even if the local server returns non-JSON or omits studio state.
async function api(route, body, {requireStudio = true} = {}) {
  let response;
  try {
    response = await fetch('/api/' + route, body !== undefined ? {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body)
    } : {cache: 'no-store'});
  } catch (err) {
    if (err instanceof TypeError) {
      throw new Error('Cannot reach simpFlow local server (127.0.0.1:8765) — relaunch the app (launch.bat or python studio.py).');
    }
    throw err;
  }
  const data = await response.json().catch(() => null);
  if (!response.ok || !data || (requireStudio && (!data.settings || !data.job))) {
    const error = new Error(data?.error || 'Unable to reach the local studio.');
    error.status = response.status;
    error.code = data?.code || '';
    throw error;
  }
  return data;
}

// Rendering goes through Blender's MCP add-on. Debug runs may render without it; the UI never names that mode.
let mcpRequired = false;      // The server refused a render because Blender wasn't connected.
let launchPendingUntil = 0;   // "Open Blender" was pressed; poll quickly until this time.
let gateShown = false;
let liveSyncLocal = null;     // {preview, synced, pending, error} from a manual re-send for the current render.
const LAUNCH_WAIT_MS = 90000;
const GATE_POLL_MS = 4000;
const GATE_POLL_FAST_MS = 1500;

function debugMode() {
  return snapshot?.debug === true;
}

function renderNeedsMcp() {
  return typeof snapshot?.renderNeedsMcp === 'boolean' ? snapshot.renderNeedsMcp : !debugMode();
}

function mcpConnected() {
  return Boolean(snapshot?.mcp?.connected && !offline);
}

function mcpGateActive() {
  return Boolean(snapshot && ready && !offline && !mcpConnected() && (renderNeedsMcp() || mcpRequired));
}

function launchPending() {
  return Date.now() < launchPendingUntil;
}

function setSelectValue(select, value, fallback) {
  if (!select) return;
  const options = [...select.options];
  if (!options.length) return;
  const findMatch = target => {
    if (target === undefined || target === null || target === '') return null;
    const str = String(target);
    return options.find(opt => opt.value === str) ||
      options.find(opt => opt.value.toLowerCase() === str.toLowerCase()) ||
      options.find(opt => opt.textContent.toLowerCase() === str.toLowerCase()) ||
      null;
  };
  const match = findMatch(value) || findMatch(fallback) || options[0];
  select.value = match.value;
}

// Populate style dropdowns with <optgroup> categories across Steps 1, 3, and Settings -> General.
function populateStyles(styles) {
  const baseList = Array.isArray(styles) && styles.length
    ? styles
    : [{id: 'courier', name: 'Parcel post', category: 'Studio'}];
  const sig = JSON.stringify(baseList.map(s => [s.id, s.name, s.category || s.group || 'Studio']));
  if (sig === lastStylesSig) return;
  lastStylesSig = sig;

  const grouped = new Map(STYLE_CATEGORIES.map(cat => [cat, []]));
  for (const entry of baseList) {
    const rawCat = String(entry.category || entry.group || 'Studio').trim();
    const matchedCat = STYLE_CATEGORIES.find(c => c.toLowerCase() === rawCat.toLowerCase()) || rawCat || 'Studio';
    if (!grouped.has(matchedCat)) grouped.set(matchedCat, []);
    grouped.get(matchedCat).push(entry);
  }

  for (const id of ['style', 'inspirationStyle', 'defaultStyle']) {
    const select = $(id);
    const prev = select.value;
    const includeCustom = id !== 'defaultStyle';
    const groups = [];

    for (const [cat, entries] of grouped) {
      const list = [...entries];
      if (includeCustom && cat === 'Custom' && !list.some(e => e.id === 'custom')) {
        list.push({id: 'custom', name: 'Custom…', category: 'Custom'});
      }
      if (!list.length) continue;
      const optgroup = document.createElement('optgroup');
      optgroup.label = cat;
      for (const entry of list) {
        const opt = document.createElement('option');
        opt.value = entry.id;
        opt.textContent = entry.name || entry.id;
        optgroup.appendChild(opt);
      }
      groups.push(optgroup);
    }

    select.replaceChildren(...groups);
    if (prev) setSelectValue(select, prev);
  }
}

function syncResPresetFromWH() {
  const w = Number($('resX').value);
  const h = Number($('resY').value);
  const match = Object.entries(RES_PRESETS).find(([, [pw, ph]]) => pw === w && ph === h);
  $('resPreset').value = match ? match[0] : 'custom';
}

function syncYawTicks() {
  const angle = Number($('angle').value);
  document.querySelectorAll('[data-angle]').forEach(button => {
    button.classList.toggle('active', Number(button.dataset.angle) === angle);
  });
}

function syncCameraControls() {
  const isPersp = $('cameraType').value === 'persp';
  $('cameraScaleLabel').textContent = isPersp ? 'Framing Distance' : 'Zoom / Scale';
  $('focalLength').disabled = !isPersp;
  $('focalLength').closest('.field').classList.toggle('dimmed', !isPersp);
  $('dofEnabled').disabled = !isPersp;
  $('dofEnabledRow').classList.toggle('dimmed', !isPersp);
  const dofActive = isPersp && $('dofEnabled').checked;
  $('dofFstop').disabled = !dofActive;
  $('dofFstopRow').classList.toggle('dimmed', !dofActive);
  $('lensHint').textContent = !isPersp
    ? 'Orthographic lens — switch to Perspective to adjust Focal Length & Depth of Field.'
    : !dofActive
      ? 'Perspective lens active — enable Depth of Field to control Aperture blur.'
      : 'Perspective + Depth of Field active — lower f-stop gives softer background blur.';
}

const BG_MODES = new Set(['studio', 'solid', 'gradient', 'image', 'transparent']);
const BG_UPLOAD_ID_RE = /^[0-9a-f]{16}\.(?:png|jpe?g|webp)$/;
// Upload IDs are stored lowercase on the server; normalize before matching or sending.
const normalizeBgUploadId = value => {
  const id = typeof value === 'string' ? value.trim().toLowerCase() : '';
  return BG_UPLOAD_ID_RE.test(id) ? id : '';
};
const BG_IMAGE_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp']);
const BG_MAX_IMAGE_BYTES = 16 * 1024 * 1024;
let bgUploadId = '';
let bgUploadName = '';
let bgThumbUrl = '';
let bgUploadPromise = null;
let bgUploadSeq = 0;

function setBgThumb(url) {
  if (bgThumbUrl && bgThumbUrl.startsWith('blob:')) URL.revokeObjectURL(bgThumbUrl);
  bgThumbUrl = url || '';
  const thumb = $('bgImageThumb');
  if (!thumb) return;
  if (bgThumbUrl) {
    thumb.src = bgThumbUrl;
    thumb.hidden = false;
  } else {
    thumb.removeAttribute('src');
    thumb.hidden = true;
  }
}

function setBgImageStatus(text, tone = '') {
  const status = $('bgImageStatus');
  if (!status) return;
  status.textContent = text;
  if (tone) status.dataset.tone = tone;
  else delete status.dataset.tone;
}

function readFileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : '');
    reader.onerror = () => reject(new Error('Could not read the selected image file.'));
    reader.readAsDataURL(file);
  });
}

function syncBgPresetSelection() {
  const mode = $('backgroundMode')?.value || 'studio';
  const bottom = ($('bgColor')?.value || '#1b2030').toLowerCase();
  const top = ($('bgColorTop')?.value || '#0f1320').toLowerCase();
  document.querySelectorAll('.bgPresetChip').forEach(btn => {
    const btnBottom = (btn.dataset.bgBottom || '').toLowerCase();
    const btnTop = (btn.dataset.bgTop || '').toLowerCase();
    const active = mode === 'solid'
      ? btnBottom === bottom
      : (btnBottom === bottom && btnTop === top);
    btn.classList.toggle('active', active);
  });
}

// Keep Background swapper controls, Transparent BG switch, and Show Backdrop aligned.
function syncBackgroundControls() {
  const select = $('backgroundMode');
  if (!select) return;
  const mode = BG_MODES.has(select.value) ? select.value : 'studio';
  if (select.value !== mode) select.value = mode;

  $('transparentBg').checked = mode === 'transparent';

  const isColor = mode === 'solid' || mode === 'gradient';
  $('bgPresetRow').hidden = !isColor;
  $('bgColorRow').hidden = !isColor;
  $('bgColorTopRow').hidden = mode !== 'gradient';
  $('bgImageRow').hidden = mode !== 'image';

  const labelText = $('bgColorLabelText') || $('bgColorLabel');
  if (labelText) labelText.textContent = mode === 'solid' ? 'Solid color' : 'Bottom color';

  $('bgColorHex').textContent = ($('bgColor').value || '#1b2030').toLowerCase();
  $('bgColorTopHex').textContent = ($('bgColorTop').value || '#0f1320').toLowerCase();
  $('clearBgImage').disabled = !bgUploadId && !bgThumbUrl && !bgUploadPromise;

  const backdropActive = mode === 'studio';
  $('showBackdrop').disabled = !backdropActive;
  $('showBackdropRow').hidden = !backdropActive;
  $('showBackdropRow').classList.toggle('dimmed', !backdropActive);
  $('showBackdropRow').title = backdropActive ? '' : 'Only used with Studio arch background';
  syncBgPresetSelection();
}

function syncStageControls() {
  syncBackgroundControls();
}

// Upload a chosen background image immediately to /api/upload with race protection.
function handleBgImageFile(file) {
  const ext = file.name.toLowerCase().split('.').pop();
  const validType = BG_IMAGE_TYPES.has(file.type) || ['png', 'jpg', 'jpeg', 'webp'].includes(ext);
  if (!validType) {
    setBgImageStatus('Choose a PNG, JPEG, or WebP background image.', 'error');
    return;
  }
  if (file.size > BG_MAX_IMAGE_BYTES) {
    setBgImageStatus('Choose a background image up to 16 MB.', 'error');
    return;
  }

  const seq = ++bgUploadSeq;
  bgUploadId = '';
  bgUploadName = file.name;
  setBgThumb(URL.createObjectURL(file));
  setBgImageStatus('Uploading background image…');
  syncBackgroundControls();

  const task = (async () => {
    try {
      const dataUrl = await readFileAsDataUrl(file);
      const res = await api('upload', {filename: file.name, dataUrl}, {requireStudio: false});
      if (seq !== bgUploadSeq) return;
      bgUploadId = normalizeBgUploadId(res.assetId);
      bgUploadName = res.filename || file.name;
      const dims = res.width && res.height ? ` (${res.width}×${res.height})` : '';
      setBgImageStatus(`Ready: ${bgUploadName}${dims}`);
    } catch (error) {
      if (seq !== bgUploadSeq) return;
      bgUploadId = '';
      bgUploadName = '';
      setBgThumb('');
      setBgImageStatus(error?.message || 'Could not upload background image.', 'error');
    } finally {
      if (seq === bgUploadSeq) {
        bgUploadPromise = null;
        syncBackgroundControls();
      }
    }
  })();
  bgUploadPromise = task;
}

function extractAssetId(value) {
  if (!value) return '';
  if (typeof value === 'string') return value;
  if (Array.isArray(value)) return extractAssetId(value[0]);
  return value.assetId || value.id || '';
}

function serializePocketItems(items) {
  if (!Array.isArray(items)) return [];
  return items.map(item => {
    if (!item || typeof item !== 'object') return item;
    const {file, ...rest} = item;
    return rest;
  });
}

function ensureSelectOption(select, value, label) {
  if (!select || !value) return;
  const exists = [...select.options].some(opt => opt.value === value);
  if (!exists) {
    const opt = document.createElement('option');
    opt.value = value;
    opt.textContent = label || value;
    select.appendChild(opt);
  }
  select.value = value;
}

// Keep #sourceMode aligned with runtime.reconstructMode only when an uploaded image is active.
function syncSourceModeFromRuntime(rt) {
  const upload = inspiration.getUpload();
  if (!upload || upload.kind === 'mesh' || $('sourceMode').value === 'mesh_import') return;
  const map = {
    local_sculpt: {value: 'image_sculpt', label: 'Uploaded image → 3D Sculpt'},
    ai_endpoint: {value: 'ai_endpoint', label: 'Local 3D AI endpoint'}
  };
  const next = map[rt?.reconstructMode];
  if (next) ensureSelectOption($('sourceMode'), next.value, next.label);
}

function formatMcpArgs(args) {
  if (Array.isArray(args)) return args.join(' ');
  return typeof args === 'string' ? args : '';
}

function parseMcpArgs(raw) {
  return String(raw ?? '').trim();
}

function runtimeDefaultsFrom(data) {
  const rt = data?.runtime || {};
  return {
    projectName: rt.projectName || 'Courier',
    blenderPath: rt.blenderPath || '',
    mcpCommand: rt.mcpCommand || '',
    mcpArgs: formatMcpArgs(rt.mcpArgs),
    mcpHost: rt.mcpHost || '127.0.0.1',
    mcpPort: rt.mcpPort !== undefined && rt.mcpPort !== null && rt.mcpPort !== '' ? Number(rt.mcpPort) : 9876,
    defaultDetail: rt.defaultDetail || 'Medium',
    defaultStyle: rt.defaultStyle || (data?.styles?.[0]?.id || 'courier'),
    defaultEngine: rt.defaultEngine || 'cycles_cpu',
    reconstructMode: rt.reconstructMode || 'local_sculpt',
    reconstructEndpoint: rt.reconstructEndpoint || '',
    ollamaModel: rt.ollamaModel || ''
  };
}

function runtimePayloadFrom(rt) {
  return {
    projectName: rt.projectName,
    blenderPath: rt.blenderPath,
    mcpCommand: rt.mcpCommand,
    mcpArgs: parseMcpArgs(rt.mcpArgs),
    mcpHost: rt.mcpHost,
    mcpPort: rt.mcpPort,
    defaultDetail: rt.defaultDetail,
    defaultStyle: rt.defaultStyle,
    defaultEngine: rt.defaultEngine,
    reconstructMode: rt.reconstructMode,
    reconstructEndpoint: rt.reconstructEndpoint,
    ollamaModel: rt.ollamaModel
  };
}

// Persist runtime.json updates and refresh the studio snapshot even if POST /api/runtime returns partial JSON.
async function saveRuntime(runtimeValues) {
  const data = await api('runtime', runtimePayloadFrom(runtimeValues), {requireStudio: false});
  if (data.settings && data.job) {
    display(data);
    return data;
  }
  const fresh = await api('studio');
  display(fresh);
  return fresh;
}

// Keep a single #customStyleBox mounted under whichever step (1 or 3) is active.
function syncCustomStyleUI() {
  const isCustom = $('style').value === 'custom';
  const box = $('customStyleBox');
  box.hidden = !isCustom;
  if (!isCustom) return;
  const inInspiration = !$('inspiration').hidden;
  const mount = inInspiration ? $('inspirationStyleMount') : $('studioStyleMount');
  if (box.parentElement !== mount) mount.appendChild(box);
}

// Hide all three workflow steps behind a full-app MCP gate for regular users when MCP is off.
function syncAppMcpWall(gate = mcpGateActive()) {
  const wall = $('appMcpWall');
  if (!wall) return;
  const blocked = Boolean(gate);
  wall.hidden = !blocked;
  steps.forEach(name => {
    $(name).hidden = blocked || name !== currentStep;
  });
  if (!blocked) {
    syncCustomStyleUI();
    return;
  }
  const pending = launchPending();
  const blenderMissing = !snapshot?.blender;
  const pf = window.setupWizard?.getPreflight?.();
  const addonMissing = pf?.mcpAddon && !pf.mcpAddon.installed;
  const launchBtn = $('appMcpWallLaunch');
  if (launchBtn) {
    launchBtn.disabled = pending;
    launchBtn.setAttribute('aria-busy', String(pending));
    launchBtn.textContent = pending ? 'Opening Blender…' : (blenderMissing ? 'Get Blender ↗' : 'Open Blender');
  }
  const textEl = $('appMcpWallText');
  if (textEl) {
    if (blenderMissing) textEl.textContent = GATE_TEXT_INSTALL;
    else if (addonMissing) textEl.textContent = 'Install the local Blender MCP add-on in Studio Setup, then launch Blender to connect.';
    else textEl.textContent = GATE_TEXT;
  }
  const statusEl = $('appMcpWallStatus');
  if (statusEl) {
    statusEl.textContent = $('mcpGateStatus')?.textContent || '';
    const tone = $('mcpGateStatus')?.dataset?.tone;
    if (tone) statusEl.dataset.tone = tone;
    else delete statusEl.dataset.tone;
  }
}

// Restore the current step on reload. Settings opens over the previous step.
function navigate() {
  const hash = location.hash.slice(1);
  const initial = snapshot?.job.rendered ? 'studio' : 'inspiration';
  if (hash !== 'settings' || !snapshot) {
    currentStep = steps.includes(hash) ? hash : initial;
  }
  const index = steps.indexOf(currentStep);
  steps.forEach((name, i) => {
    if (i === index) links[i].setAttribute('aria-current', 'step');
    else links[i].removeAttribute('aria-current');
  });
  $('stepNo').textContent = 'Step 0' + (index + 1) + ' / 03';
  $('title').textContent = ['Inspiration', 'Creative direction', 'Blender studio'][index];
  document.title = $('title').textContent + ' · simpFlow';
  syncAppMcpWall();
  window.scrollTo(0, 0);
  if (hash === 'settings' && snapshot) openMenu('general');
}

// Apply saved settings to the live workspace controls separately from the modal draft.
function restoreControls() {
  const {theme, angle} = snapshot.settings;
  document.documentElement.dataset.theme = theme;
  $('angle').value = $('slider').value = angle;
  applyCapForSource($('sourceMode').value);
  syncYawTicks();
}

const DEFAULT_REF_CAPTION = 'Click the image to sample a color for the cap and bag flap.';
const UPLOAD_REF_CAPTION = 'Drag a box around the subject (B), or paint Keep (K) / Remove (R).';

function syncReferenceCaption() {
  const caption = document.querySelector('#inspiration .viewer .caption');
  if (!caption) return;
  const hasBlobPreview = String(inspiration.previewURL?.() || '').startsWith('blob:');
  const isMesh = Boolean(inspiration.getPendingMesh?.() || inspiration.getUpload?.()?.kind === 'mesh');
  const uploadedImageActive = Boolean(window.isolate?.isActive?.() || (hasBlobPreview && !isMesh));
  const next = uploadedImageActive ? UPLOAD_REF_CAPTION : DEFAULT_REF_CAPTION;
  if (caption.textContent !== next) caption.textContent = next;
}

function hydrateInitialControls(data) {
  populateStyles(data.styles);
  const last = data.job.rendered;
  const rt = runtimeDefaultsFrom(data);

  if (document.activeElement !== $('projectName')) {
    $('projectName').value = rt.projectName;
  }

  const promptText = last?.prompt ?? '';
  $('prompt').value = promptText;
  $('directionNotes').value = promptText;
  $('notes').textContent = promptText.trim() || 'Adjust the five colors and proportions before rendering.';

  setSelectValue($('detail'), last?.detail, rt.defaultDetail);
  setSelectValue($('inspirationDetail'), $('detail').value);
  setSelectValue($('style'), last?.style, rt.defaultStyle);
  setSelectValue($('inspirationStyle'), $('style').value);
  setSelectValue($('engine'), last?.engine, rt.defaultEngine);
  setSelectValue($('sourceMode'), last?.sourceMode, 'courier');
  syncSourceModeFromRuntime(rt);
  setSelectValue($('capSocket'), last?.socket, 'head_top');
  setSelectValue($('pose'), last?.pose, 'neutral');

  const resX = last?.resolutionX ?? last?.resolution ?? 864;
  const resY = last?.resolutionY ?? last?.resolution ?? 864;
  $('resX').value = resX;
  $('resY').value = resY;
  syncResPresetFromWH();

  setSelectValue($('qualityPreset'), last?.qualityPreset, 'balanced');
  setSelectValue($('outputFormat'), last?.outputFormat, 'PNG');
  $('maxBounces').value = last?.maxBounces ?? 6;
  $('denoise').checked = last?.denoise ?? true;
  $('adaptiveThreshold').value = last?.adaptiveThreshold ?? 0.02;
  $('sharpen').value = last?.sharpen ?? 0.1;
  setSelectValue($('colorLook'), last?.colorLook, 'None');

  setSelectValue($('cameraType'), last?.cameraType, 'ortho');
  $('focalLength').value = last?.focalLength ?? 50;
  $('dofEnabled').checked = Boolean(last?.dofEnabled);
  $('dofFstop').value = last?.dofFstop ?? 4.0;

  $('lightIntensity').value = last?.lightIntensity ?? 1.0;
  $('rimIntensity').value = last?.rimIntensity ?? 1.0;
  $('lightYaw').value = last?.lightYaw ?? 0;
  const restoredBgMode = BG_MODES.has(last?.backgroundMode)
    ? last.backgroundMode
    : (last?.transparentBg ? 'transparent' : 'studio');
  setSelectValue($('backgroundMode'), restoredBgMode, 'studio');
  $('bgColor').value = hexRe.test(last?.bgColor || '') ? last.bgColor.toLowerCase() : '#1b2030';
  $('bgColorTop').value = hexRe.test(last?.bgColorTop || '') ? last.bgColorTop.toLowerCase() : '#0f1320';
  $('transparentBg').checked = restoredBgMode === 'transparent';
  bgUploadSeq += 1;
  bgUploadPromise = null;
  const savedBgId = normalizeBgUploadId(last?.bgUploadId);
  bgUploadId = savedBgId;
  bgUploadName = savedBgId;
  if (savedBgId) {
    setBgThumb('/uploads/' + savedBgId);
    setBgImageStatus('Using saved image: ' + savedBgId);
  } else {
    setBgThumb('');
    setBgImageStatus('No background image selected.');
  }
  $('showBackdrop').checked = last?.showBackdrop ?? true;
  $('showPlinth').checked = last?.showPlinth ?? true;

  $('customStylePrompt').value = last?.customStyle || '';
  $('elevation').value = last?.elevation ?? 9;
  $('cameraScale').value = last?.scale ?? 5.05;
  $('samples').value = last?.samples ?? 32;
  $('exposure').value = last?.exposure ?? 0;

  // The last courier render's cap state carries over; uploaded sources always reopen with the
  // cap off so a person photo or mesh never inherits the courier hat by accident.
  const lastSource = last?.sourceMode || 'courier';
  if (typeof last?.equipped === 'boolean' && !UPLOADED_SOURCES.has(lastSource)) capChoice[lastSource] = last.equipped;
  restoreControls();
  if (last?.angle !== undefined) $('angle').value = $('slider').value = last.angle;
  syncYawTicks();
  syncCameraControls();
  syncStageControls();
  syncCustomStyleUI();
  direction.syncSource?.();
  window.isolate?.refresh?.();
  syncReferenceCaption();
}

// Changes to the illustration, colors, proportions, influences, source, or notes reopen review.
function edit({accent, prompt, sourceMode} = {}) {
  if (accent) direction.setPalette({accent});
  if (sourceMode) setSelectValue($('sourceMode'), sourceMode, 'courier');
  if (prompt !== undefined) {
    if (document.activeElement !== $('prompt')) $('prompt').value = prompt;
    if (document.activeElement !== $('directionNotes')) $('directionNotes').value = prompt;
    $('notes').textContent = prompt.trim() || 'Adjust the five colors and proportions before rendering.';
  }
  approved = null;
  update();
  if (sourceMode) {
    direction.syncSource?.();
    window.isolate?.refresh?.();
    syncReferenceCaption();
  }
}

// Give each step a visible state independent of which page is selected.
function mark(id, caption, state) {
  $(id).textContent = caption;
  $(id).closest('a').dataset.state = state;
}

// Enable rendering only for a reviewed drawing, a reachable Blender binary and a connected Blender.
function update() {
  const job = snapshot?.job;
  const running = job?.status === 'running';
  const busy = running || saving || offline || !ready;
  const available = !!snapshot?.blender;
  const gate = mcpGateActive();
  const colors = direction.palette();
  const props = direction.proportions();

  const paletteStale = Boolean(
    job?.rendered?.palette &&
    Object.keys(colors).some(key => colors[key] !== job.rendered.palette[key])
  );
  const propsStale = Boolean(
    job?.rendered && (
      (job.rendered.widthScale != null && Math.abs(props.widthScale - job.rendered.widthScale) > 1e-4) ||
      (job.rendered.heightScale != null && Math.abs(props.heightScale - job.rendered.heightScale) > 1e-4)
    )
  );
  const sourceMode = $('sourceMode').value;
  if (ready) syncCapToSource();
  syncCapUI();
  syncReferenceCaption();
  const upload = inspiration.getUpload?.() || null;
  const pendingMeshName = inspiration.getPendingMesh?.()?.name || '';
  const sourceStale = Boolean(job?.rendered?.sourceMode && sourceMode !== job.rendered.sourceMode);
  const stale = paletteStale || propsStale || sourceStale;

  if (sourceMode === 'courier') {
    $('activeSourceTag').textContent = 'Source: Built-in Courier demo';
  } else if (sourceMode === 'image_sculpt') {
    $('activeSourceTag').textContent = upload?.filename
      ? 'Image: ' + upload.filename
      : (job?.rendered?.uploadId && job.rendered.sourceMode === 'image_sculpt'
        ? 'Image upload: ' + job.rendered.uploadId
        : 'Image sculpt · choose an image in Step 1');
  } else if (sourceMode === 'mesh_import') {
    const meshName = pendingMeshName || (upload?.kind === 'mesh' ? upload.filename : '');
    $('activeSourceTag').textContent = meshName
      ? 'Mesh: ' + meshName
      : (job?.rendered?.uploadId && job.rendered.sourceMode === 'mesh_import'
        ? 'Mesh upload: ' + job.rendered.uploadId
        : 'Mesh import · import .glb/.obj in Step 1');
  } else {
    $('activeSourceTag').textContent = upload?.filename
      ? 'AI endpoint · ref: ' + upload.filename
      : 'Source: Local 3D AI endpoint';
  }

  mark('inputState', ready ? 'Reference ready' : 'Loading', ready ? 'ready' : 'busy');
  mark('artState', approved ? 'Approved' : 'Review needed', approved ? 'ready' : 'busy');
  if (offline || !available) mark('renderState', offline ? 'Offline' : 'Blender missing', 'error');
  else if (running) mark('renderState', 'Rendering', 'busy');
  else if (gate) mark('renderState', 'Connect Blender', 'busy');
  else if (job.status === 'failed') mark('renderState', 'Render failed', 'error');
  else mark('renderState', approved ? 'Ready' : 'Awaiting approval', approved ? 'ready' : 'busy');

  $('sampleColorPicker').value = colors.accent || '#e24936';
  if (document.activeElement !== $('sampleColorHex')) {
    $('sampleColorHex').value = colors.accent || '';
    $('sampleColorHex').removeAttribute('aria-invalid');
  }

  $('colors').replaceChildren(...Object.values(colors).map(color => {
    const swatch = document.createElement('i');
    swatch.style.background = color;
    return swatch;
  }));

  const canSyncMcp = Boolean(mcpConnected() && job?.preview);
  const liveNoteVisible = syncLiveSyncNote(job, canSyncMcp && !running);
  syncMcpGate(gate);
  syncAppMcpWall(gate);
  $('options').disabled = busy;
  $('primary').hidden = gate;
  $('primary').disabled = busy || !approved || !available || gate;
  $('primary').textContent = running ? 'Rendering…' : 'Render scene';
  // Quick A/B: re-render the approved drawing with the courier cap flipped.
  $('swap').hidden = gate || !job?.rendered || !approved || stale;
  $('swap').disabled = $('primary').disabled;
  $('swap').textContent = job?.rendered?.equipped ? 'Render without courier cap' : 'Render with courier cap';
  $('syncMcp').hidden = !canSyncMcp || liveNoteVisible;
  $('syncMcp').disabled = !canSyncMcp || saving || running;
  $('approve').disabled = !ready;
  $('reviewHint').hidden = !ready || (approved && !stale);
  $('reviewHint').textContent = approved
    ? 'Last result uses a different drawing or source.'
    : 'Approve the updated drawing to render.';
  $('reviewLink').hidden = !!approved;
  $('save').disabled = $('saveOnly').disabled = saving || offline || !ready;
  $('openSettings').disabled = !snapshot;
  $('download').hidden = available || !snapshot || gate;
  syncCameraControls();
  syncStageControls();
}

const GATE_TEXT = 'simpFlow renders through Blender’s MCP add-on. Open Blender and we’ll connect automatically.';
const GATE_TEXT_INSTALL = 'simpFlow renders through Blender’s MCP add-on. Install Blender, then open it here and we’ll connect automatically.';

function setGateStatus(text, tone = '') {
  $('mcpGateStatus').textContent = text;
  if (tone) $('mcpGateStatus').dataset.tone = tone;
  else delete $('mcpGateStatus').dataset.tone;
}

// Swap Step 3's render action for a calm "Connect Blender" card while the MCP bridge is down.
function syncMcpGate(gate) {
  const wasShown = gateShown;
  gateShown = gate;
  $('mcpGate').hidden = !gate;
  if (!gate) {
    if (wasShown && mcpConnected()) $('mcpAnnounce').textContent = 'Blender connected. Ready to render.';
    launchPendingUntil = 0;
    setGateStatus('');
    return;
  }
  if (!wasShown) $('mcpAnnounce').textContent = '';
  if (launchPendingUntil && !launchPending()) {
    launchPendingUntil = 0;
    setGateStatus('Blender hasn’t connected yet. Once it finishes opening, this updates on its own.', 'warn');
  }
  const pending = launchPending();
  const blenderMissing = !snapshot?.blender;
  const action = $('openBlenderGate');
  action.disabled = pending;
  action.setAttribute('aria-busy', String(pending));
  action.textContent = pending ? 'Opening Blender…' : (blenderMissing ? 'Get Blender ↗' : 'Open Blender');
  $('mcpGateText').textContent = blenderMissing ? GATE_TEXT_INSTALL : GATE_TEXT;
}

async function openBlenderFromGate() {
  if (launchPending()) return;
  if (!snapshot?.blender) {
    window.open(snapshot?.download || 'https://www.blender.org/download/', '_blank', 'noopener');
    return;
  }
  launchPendingUntil = Date.now() + LAUNCH_WAIT_MS;
  setGateStatus('Opening Blender… we’ll connect as soon as it’s ready.');
  update();
  try {
    const res = await api('blender/launch', {withMcp: true}, {requireStudio: false});
    if (res?.addonError) {
      setGateStatus(
        `Warning: ${res.addonError}${res.addonHint ? ' ' + res.addonHint : ''}`,
        'warn'
      );
    } else {
      setGateStatus('Waiting for Blender to finish loading…');
    }
  } catch (error) {
    launchPendingUntil = 0;
    setGateStatus(error.message || 'Couldn’t open Blender.', 'warn');
    update();
    return;
  }
  clearTimeout(timer);
  timer = setTimeout(refresh, GATE_POLL_FAST_MS);
}

// After a render, quietly confirm the scene opened in the live Blender, or offer a retry.
// Returns true while the note is visible so the duplicate send button can stay hidden.
function syncLiveSyncNote(job, canSync) {
  const note = $('liveSync');
  const local = liveSyncLocal && liveSyncLocal.preview === job?.preview ? liveSyncLocal : null;
  const info = local || job?.liveSync || job?.rendered?.liveSync || null;
  const show = Boolean(info && job?.status === 'done' && job?.preview && mcpConnected());
  let state = '';
  let text = '';
  if (show && info.pending) {
    state = 'pending';
    text = 'Opening in Blender…';
  } else if (show && info.synced) {
    state = 'ok';
    text = 'Opened in Blender';
  } else if (show) {
    state = 'failed';
    text = 'Couldn’t open this scene in Blender.';
  }
  if (state) note.dataset.state = state;
  else delete note.dataset.state;
  if ($('liveSyncText').textContent !== text) $('liveSyncText').textContent = text;
  note.title = state === 'failed' && info.error ? String(info.error) : '';
  $('liveSyncRetry').hidden = !(state === 'failed' && canSync);
  $('liveSyncRetry').disabled = saving;
  return Boolean(state);
}

function formatRenderCaption(job) {
  const last = job.rendered;
  if (job.status !== 'done' || !last) return job.message || 'Ready for first render';
  const parts = [];
  const w = job.width ?? last.resolutionX ?? last.resolution;
  const h = job.height ?? last.resolutionY ?? last.resolution;
  if (w && h) parts.push(`${w}×${h}`);
  if (last.outputFormat) parts.push(last.outputFormat);
  if (last.style) parts.push(last.style);
  if (last.engine) parts.push(last.engine);
  const tris = job.tris ?? job.stats?.tris ?? last.tris;
  if (tris != null) parts.push(`${Number(tris).toLocaleString()} tris`);
  if (job.message) parts.push(job.message);
  return parts.join(' · ');
}

function renderMcpStatus(mcp, statusTarget = $('mcpState')) {
  if (!mcp) {
    statusTarget.textContent = 'Off · Blender isn’t connected yet.';
    statusTarget.classList.remove('connected');
    $('mcpCommandStatus').textContent = '';
    return;
  }
  const endpoint = `${mcp.host || '127.0.0.1'}:${mcp.port || 9876}`;
  if (mcp.connected) {
    statusTarget.textContent = `Connected · Blender is ready on ${endpoint}`;
    statusTarget.classList.add('connected');
  } else {
    statusTarget.textContent = renderNeedsMcp()
      ? `Off · Open Blender to connect on ${endpoint}`
      : `Off · Not connected on ${endpoint}`;
    statusTarget.classList.remove('connected');
  }
  if (!mcp.command) {
    $('mcpCommandStatus').textContent = 'No MCP command configured.';
  } else if (mcp.commandFound) {
    $('mcpCommandStatus').textContent = `Found: ${mcp.commandPath || mcp.command}`;
  } else {
    $('mcpCommandStatus').textContent = `Command "${mcp.command}" not found on PATH.`;
  }
}

// Keep the Settings -> Blender dropdown synchronized with detected installs and custom paths.
function syncBlenderSelect(list) {
  const select = $('blenderSelect');
  if (!select) return;
  const installs = Array.isArray(list) ? list : [];
  const draftPath = $('blenderPath').value.trim();
  const latestVer = installs[0]?.version || '';

  const opts = [];
  const autoOpt = document.createElement('option');
  autoOpt.value = '';
  autoOpt.textContent = latestVer ? `Auto (Latest — Blender ${latestVer})` : 'Auto-detect Blender';
  opts.push(autoOpt);

  installs.forEach((item, i) => {
    const opt = document.createElement('option');
    opt.value = item.path;
    opt.textContent = `Blender ${item.version || 'Unknown'}${i === 0 && item.version ? ' (Latest)' : ''} — ${item.path}`;
    opts.push(opt);
  });

  const matched = draftPath
    ? installs.find(item => String(item.path || '').toLowerCase() === draftPath.toLowerCase())
    : null;
  if (draftPath && !matched) {
    const customOpt = document.createElement('option');
    customOpt.value = draftPath;
    customOpt.textContent = `Custom — ${draftPath}`;
    opts.push(customOpt);
  }

  select.replaceChildren(...opts);
  select.value = draftPath ? (matched ? matched.path : draftPath) : '';
}

function renderInstallations(list) {
  syncBlenderSelect(list);
  const container = $('installations');
  const draftPath = $('blenderPath').value.trim();
  const activePath = draftPath || snapshot?.blender || '';
  if (!Array.isArray(list) || !list.length) {
    const empty = document.createElement('div');
    empty.className = 'influenceEmpty';
    empty.textContent = 'No Blender installations detected automatically. Click Scan or Browse…';
    container.replaceChildren(empty);
    return;
  }
  const rows = list.map(item => {
    const row = document.createElement('div');
    row.className = 'installRow';

    const ver = document.createElement('span');
    ver.className = 'installVer';
    ver.textContent = item.version || 'Blender';

    const pathCode = document.createElement('code');
    pathCode.className = 'installPath';
    pathCode.textContent = item.path;
    pathCode.title = item.path;

    const isActive = activePath && item.path.toLowerCase() === activePath.toLowerCase();
    const useBtn = document.createElement('button');
    useBtn.type = 'button';
    useBtn.className = 'btnSm';
    useBtn.textContent = isActive ? 'Active' : 'Use';
    useBtn.disabled = Boolean(isActive);
    useBtn.onclick = () => {
      $('blenderPath').value = item.path;
      renderInstallations(snapshot?.installations || list);
      updateDirtyIndicator();
    };

    row.append(ver, pathCode);
    if (isActive) {
      const badge = document.createElement('span');
      badge.className = 'activeTag';
      badge.textContent = 'Selected';
      row.append(badge);
    }
    row.append(useBtn);
    return row;
  });
  container.replaceChildren(...rows);
}

// Always caption the previous result with its own recipe and update service LEDs.
function display(data) {
  snapshot = data;
  populateStyles(data.styles);

  const {job, blender, blenderVersion, download, mcp, envOverride} = data;
  const version = blenderVersion ? 'Blender ' + blenderVersion : 'Blender';
  const running = job.status === 'running';
  const blenderText = version + (running ? ' · Rendering' : blenderVersion ? ' · Ready' : blender ? ' · Unverified' : ' · Missing');

  $('runtime').textContent = blenderText;
  const blenderBtn = $('serviceBlender');
  blenderBtn.classList.toggle('ready', Boolean(blenderVersion && !running && !offline));
  blenderBtn.classList.toggle('busy', Boolean(running || (blender && !blenderVersion && !offline)));
  blenderBtn.classList.toggle('error', Boolean(!blender || offline));
  blenderBtn.title = blender || 'No Blender installation detected';

  const mcpBtn = $('serviceMcp');
  const isMcpConnected = mcpConnected();
  if (isMcpConnected) mcpRequired = false;
  mcpBtn.classList.toggle('ready', isMcpConnected);
  $('mcpBadge').textContent = isMcpConnected ? 'Blender MCP · Connected' : 'Blender MCP · Off';
  mcpBtn.title = mcp ? `${mcp.host || '127.0.0.1'}:${mcp.port || 9876} · ${mcp.commandPath || mcp.command || 'no command'}` : '';

  if (document.activeElement !== $('projectName') && !prefs.open) {
    $('projectName').value = data.runtime?.projectName || 'Courier';
  }

  $('version').textContent = blenderText + (blender ? ' · ' + blender : '');
  $('envNotice').hidden = !envOverride;
  $('mcpEnvNotice').hidden = !data.mcpEnvOverride;
  $('download').href = $('getBlender').href = download || '#';
  $('message').classList.toggle('failed', job.status === 'failed');
  $('message').textContent = formatRenderCaption(job);

  const canDownload = Boolean(job.status === 'done' && job.downloadUrl);
  $('downloadRender').href = canDownload ? job.downloadUrl : '';
  $('downloadRender').hidden = !canDownload;

  const w = job.width ?? job.rendered?.resolutionX;
  const h = job.height ?? job.rendered?.resolutionY;
  if (w && h) $('dimensions').textContent = `${w} × ${h}`;

  const image = $('image');
  if (job.preview && image.getAttribute('src') !== job.preview) image.src = job.preview;

  syncCustomStyleUI();
  update();
  clearTimeout(timer);
  if (running) timer = setTimeout(refresh, 1200);
  else if (mcpGateActive()) timer = setTimeout(refresh, launchPending() ? GATE_POLL_FAST_MS : GATE_POLL_MS);
}

// Link to an optional local add-on when one is installed.
function showExtension(link) {
  const anchor = $('extensionLink');
  anchor.hidden = !link;
  if (!link) return;
  anchor.href = link.href;
  anchor.firstElementChild.textContent = link.label;
}

// Preserve the user's drawing during polling and when reconnecting.
async function refresh() {
  try {
    const data = await api('studio');
    showExtension(data.extension);
    offline = false;
    $('error').hidden = true;
    if (!ready) {
      await direction.init(edit);
      await inspiration.init(edit);
      direction.setPalette(data.job.rendered?.palette);
      direction.setProportions({
        widthScale: data.job.rendered?.widthScale ?? 1,
        heightScale: data.job.rendered?.heightScale ?? 1
      });
      if (!$('sourceError').hidden) throw new Error('Sample unavailable');
      ready = true;
      snapshot = data;
      hydrateInitialControls(data);
      approved = data.job.rendered ? {palette: direction.palette(), ...direction.proportions()} : null;
      navigate();
    }
    display(data);
    if (ready && !setupInitialized) {
      setupInitialized = true;
      window.setupWizard?.init({
        api,
        openMenu,
        refreshStudio: refresh,
        runtimeDefaultsFrom,
        runtimePayloadFrom,
        getSnapshot: () => snapshot
      });
    }
  } catch (error) {
    offline = true;
    $('runtime').textContent = 'Studio offline';
    $('serviceBlender').classList.remove('ready', 'busy');
    $('serviceBlender').classList.add('error');
    $('serviceMcp').classList.remove('ready');
    showError(error);
    clearTimeout(timer);
    if (snapshot?.job?.status === 'running') {
      timer = setTimeout(refresh, 2500);
    }
  }
}

// Surface rejected requests outside the viewport.
function showError(error) {
  $('errorText').textContent = error.message;
  $('error').hidden = false;
  update();
}

// Submit a frozen set of controls and perform deferred uploads only on Step 3 render.
async function render(swap) {
  if ($('primary').disabled || !$('controls').reportValidity()) return;
  saving = true;
  $('error').hidden = true;
  update();
  try {
    const sourceMode = $('sourceMode').value;
    const styleId = $('style').value;
    const pockets = typeof direction.getPockets === 'function'
      ? direction.getPockets()
      : {directionMode: 'none', tweakImages: [], pivotImages: []};

    // Settle the background choice first so a missing custom image never costs a subject upload.
    if (bgUploadPromise) await bgUploadPromise;
    const backgroundMode = $('backgroundMode').value;
    if (backgroundMode === 'image' && !bgUploadId) {
      if (!($('bgImageStatus').dataset.tone === 'error' && $('bgImageStatus').textContent)) {
        setBgImageStatus('Choose a PNG, JPEG, or WebP background image before rendering.', 'error');
      }
      const section = $('bgImageRow')?.closest('details.ctrlSection');
      if (section) section.open = true;
      $('chooseBgImage')?.focus();
      return;
    }

    let uploadId = '';
    if (sourceMode === 'image_sculpt' || sourceMode === 'ai_endpoint') {
      if (pockets.directionMode === 'pivot' && typeof direction.ensurePivotUploaded === 'function') {
        uploadId = extractAssetId(await direction.ensurePivotUploaded());
      }
      if (!uploadId && typeof inspiration.ensureUploaded === 'function') {
        uploadId = extractAssetId(await inspiration.ensureUploaded());
      }
    } else if (sourceMode === 'mesh_import' && typeof inspiration.ensureMeshUploaded === 'function') {
      uploadId = extractAssetId(await inspiration.ensureMeshUploaded());
    }

    if (!uploadId && sourceMode !== 'courier' && snapshot.job.rendered?.sourceMode === sourceMode) {
      uploadId = snapshot.job.rendered?.uploadId || '';
    }

    const resolutionX = $('resX').valueAsNumber;
    const resolutionY = $('resY').valueAsNumber;
    const tweakImages = serializePocketItems(pockets.tweakImages);
    const pivotImages = serializePocketItems(pockets.pivotImages);

    const options = {
      theme: snapshot.settings.theme,
      angle: $('angle').valueAsNumber,
      equipped: swap ? !snapshot.job.rendered.equipped : $('equipped').checked,
      palette: approved.palette,
      detail: $('detail').value,
      style: styleId,
      customStyle: styleId === 'custom' ? $('customStylePrompt').value.trim() : '',
      engine: $('engine').value,
      socket: $('capSocket').value,
      pose: $('pose').value,
      elevation: $('elevation').valueAsNumber,
      scale: $('cameraScale').valueAsNumber,
      resolution: Math.max(resolutionX, resolutionY),
      resolutionX,
      resolutionY,
      qualityPreset: $('qualityPreset').value,
      maxBounces: $('maxBounces').valueAsNumber,
      denoise: $('denoise').checked,
      adaptiveThreshold: $('adaptiveThreshold').valueAsNumber,
      sharpen: $('sharpen').valueAsNumber,
      colorLook: $('colorLook').value,
      outputFormat: $('outputFormat').value,
      cameraType: $('cameraType').value,
      focalLength: Number.isFinite($('focalLength').valueAsNumber) ? $('focalLength').valueAsNumber : 50,
      dofEnabled: $('dofEnabled').checked,
      dofFstop: Number.isFinite($('dofFstop').valueAsNumber) ? $('dofFstop').valueAsNumber : 4.0,
      lightIntensity: $('lightIntensity').valueAsNumber,
      rimIntensity: $('rimIntensity').valueAsNumber,
      lightYaw: $('lightYaw').valueAsNumber,
      backgroundMode,
      bgColor: ($('bgColor').value || '#1b2030').toLowerCase(),
      bgColorTop: ($('bgColorTop').value || '#0f1320').toLowerCase(),
      bgUploadId: bgUploadId || '',
      transparentBg: backgroundMode === 'transparent',
      showBackdrop: $('showBackdrop').checked,
      showPlinth: $('showPlinth').checked,
      samples: $('samples').valueAsNumber,
      exposure: $('exposure').valueAsNumber,
      widthScale: approved.widthScale,
      heightScale: approved.heightScale,
      prompt: $('prompt').value,
      projectName: $('projectName').value.trim() || snapshot.runtime?.projectName || 'Courier',
      directionMode: pockets.directionMode || 'none',
      tweakImages,
      pivotImages,
      influences: tweakImages.map(({name, weight}) => ({name, weight})),
      sourceMode,
      uploadId
    };

    liveSyncLocal = null;
    display(await api('render', options));
    // The quick-flip button is an explicit cap choice for this source kind.
    if (swap) capChoice[sourceMode] = options.equipped;
    $('equipped').checked = options.equipped;
    syncCapUI();
  } catch (error) {
    if (error.code === 'mcp_required') {
      // Blender dropped between polls: show the connect card instead of an error banner.
      mcpRequired = true;
      if (snapshot?.mcp) snapshot.mcp.connected = false;
      $('error').hidden = true;
      setTimeout(refresh, 0);
    } else {
      showError(error);
    }
  } finally {
    saving = false;
    update();
  }
}

function collectSettingsDraft() {
  return {
    theme: $('theme').value,
    angle: $('defaultAngle').valueAsNumber,
    equipped: $('defaultHat').checked
  };
}

function collectRuntimeDraft() {
  return {
    projectName: $('defaultProjectName').value.trim() || 'Courier',
    blenderPath: $('blenderPath').value.trim(),
    mcpCommand: $('mcpCommand').value.trim(),
    mcpArgs: $('mcpArgs').value.trim(),
    mcpHost: $('mcpHost').value.trim() || '127.0.0.1',
    mcpPort: Number($('mcpPort').value),
    defaultDetail: $('defaultDetail').value,
    defaultStyle: $('defaultStyle').value,
    defaultEngine: $('defaultEngine').value,
    reconstructMode: $('reconstructMode').value,
    reconstructEndpoint: $('reconstructEndpoint').value.trim(),
    ollamaModel: $('ollamaModel').value.trim()
  };
}

function collectSplashDraft() {
  return Boolean($('showSplashOnLaunch')?.checked);
}

function updateDirtyIndicator() {
  if (!draftBaseline || !prefs.open) return;
  const current = JSON.stringify({
    settings: collectSettingsDraft(),
    runtime: collectRuntimeDraft(),
    showSplashOnLaunch: collectSplashDraft()
  });
  $('dirtyDot').hidden = current === draftBaseline;
}

function setSaveError(message = '') {
  $('saveError').textContent = message;
  $('saveError').hidden = !message;
}

// The modal has its own navigation and a private, cancellable draft across all 4 tabs.
function openMenu(page) {
  if (!snapshot) return;
  if (!prefs.open) {
    populateStyles(snapshot.styles);
    const rt = runtimeDefaultsFrom(snapshot);

    $('defaultProjectName').value = rt.projectName;
    $('theme').value = snapshot.settings.theme;
    $('defaultAngle').value = snapshot.settings.angle;
    $('defaultHat').checked = snapshot.settings.equipped;
    setSelectValue($('defaultDetail'), rt.defaultDetail);
    setSelectValue($('defaultStyle'), rt.defaultStyle);
    setSelectValue($('defaultEngine'), rt.defaultEngine);

    $('blenderPath').value = rt.blenderPath;
    $('scanStatus').textContent = '';
    renderInstallations(snapshot.installations);

    $('mcpCommand').value = rt.mcpCommand;
    $('mcpArgs').value = rt.mcpArgs;
    $('mcpHost').value = rt.mcpHost;
    $('mcpPort').value = rt.mcpPort;
    $('mcpToolsList').hidden = true;
    $('mcpToolsList').replaceChildren();
    renderMcpStatus(snapshot.mcp);

    ensureSelectOption($('reconstructMode'), rt.reconstructMode);
    $('reconstructEndpoint').value = rt.reconstructEndpoint;
    $('ollamaModel').value = rt.ollamaModel;

    const pf = window.setupWizard?.getPreflight?.();
    if ($('showSplashOnLaunch')) {
      $('showSplashOnLaunch').checked = pf?.summary ? !pf.summary.dismissed : false;
    }

    draftBaseline = JSON.stringify({
      settings: collectSettingsDraft(),
      runtime: collectRuntimeDraft(),
      showSplashOnLaunch: collectSplashDraft()
    });
    $('dirtyDot').hidden = true;
    setSaveError();
    prefs.showModal();
  }
  prefs.querySelectorAll('[data-page]').forEach(panel => {
    panel.hidden = panel.dataset.page !== page;
  });
  prefs.querySelectorAll('[data-menu]').forEach(button => {
    if (button.dataset.menu === page) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  });
}

// Save explicit settings and runtime changes; Cancel/close discards unsaved edits.
async function persistSettings({closeAfter}) {
  if (saving || offline || !ready) return;
  if (!$('prefs').reportValidity()) return;

  const prevRuntime = runtimeDefaultsFrom(snapshot);
  const nextSettings = collectSettingsDraft();
  const nextRuntime = collectRuntimeDraft();
  const nextShowSplash = collectSplashDraft();
  const baseline = JSON.parse(draftBaseline);
  const settingsChanged = JSON.stringify(nextSettings) !== JSON.stringify(baseline.settings);
  const runtimeChanged = JSON.stringify(nextRuntime) !== JSON.stringify(baseline.runtime);
  const splashChanged = nextShowSplash !== baseline.showSplashOnLaunch;

  if (!settingsChanged && !runtimeChanged && !splashChanged) {
    if (closeAfter) prefs.close();
    return;
  }
  // A new Settings default for the courier cap replaces this session's courier choice.
  if (nextSettings.equipped !== baseline.settings.equipped) delete capChoice.courier;

  saving = true;
  setSaveError();
  update();
  try {
    if (settingsChanged) {
      const res = await api('settings', nextSettings, {requireStudio: false});
      if (res.settings && res.job) display(res);
      else display(await api('studio'));
    }
    let installResult;
    if (runtimeChanged) {
      await saveRuntime(nextRuntime);
      const pf = await window.setupWizard?.refresh?.({silent: true});
      if (pf && nextRuntime.blenderPath !== prevRuntime.blenderPath && !snapshot.envOverride) {
        installResult = await window.setupWizard.installAddon(pf);
      }
    }
    if (splashChanged) {
      await api('setup/dismiss', {dismissed: !nextShowSplash}, {requireStudio: false});
      await window.setupWizard?.refresh?.({silent: true});
    }

    restoreControls();
    $('projectName').value = nextRuntime.projectName;
    if (nextRuntime.defaultDetail !== prevRuntime.defaultDetail) {
      setSelectValue($('detail'), nextRuntime.defaultDetail);
      setSelectValue($('inspirationDetail'), $('detail').value);
    }
    if (nextRuntime.defaultStyle !== prevRuntime.defaultStyle) {
      setSelectValue($('style'), nextRuntime.defaultStyle);
      setSelectValue($('inspirationStyle'), $('style').value);
      syncCustomStyleUI();
    }
    if (nextRuntime.defaultEngine !== prevRuntime.defaultEngine) {
      setSelectValue($('engine'), nextRuntime.defaultEngine);
    }
    syncSourceModeFromRuntime(nextRuntime);

    renderInstallations(snapshot.installations);
    renderMcpStatus(snapshot.mcp);
    draftBaseline = JSON.stringify({
      settings: collectSettingsDraft(),
      runtime: collectRuntimeDraft(),
      showSplashOnLaunch: collectSplashDraft()
    });
    $('dirtyDot').hidden = true;
    if (installResult?.ok === false) {
      setSaveError('Settings saved. ' + installResult.message);
    } else if (closeAfter) prefs.close();
  } catch (error) {
    setSaveError(error.message);
  } finally {
    saving = false;
    update();
  }
}

async function pickExecutable(kind, inputEl, title) {
  setSaveError();
  try {
    const res = await api('pick-path', {
      title,
      initial: inputEl.value.trim(),
      kind
    }, {requireStudio: false});
    if (res?.path) {
      inputEl.value = res.path;
      if (kind === 'blender') renderInstallations(snapshot?.installations || []);
      updateDirtyIndicator();
    }
  } catch (error) {
    setSaveError(error.message);
  }
}

async function runProbe(mode) {
  setSaveError();
  const draft = collectRuntimeDraft();
  const btn = mode === 'blender' ? $('scanBlender') : $('testMcp');
  btn.disabled = true;
  if (mode === 'blender') $('scanStatus').textContent = 'Scanning installations…';
  else $('mcpState').textContent = 'Probing MCP command and socket…';

  try {
    const res = await api('runtime/scan', runtimePayloadFrom(draft), {requireStudio: false});
    if (Array.isArray(res.installations)) {
      if (snapshot) snapshot.installations = res.installations;
      renderInstallations(res.installations);
    }
    const probe = res.probe || {};
    if (mode === 'blender') {
      const count = Array.isArray(res.installations) ? res.installations.length : 0;
      const resolved = probe.blenderVersion
        ? `Probe ready: Blender ${probe.blenderVersion} (${probe.blender})`
        : probe.blender
          ? `Found unverified binary: ${probe.blender}`
          : 'No valid Blender executable resolved for current path.';
      $('scanStatus').textContent = `${count} installation${count === 1 ? '' : 's'} detected · ${resolved}`;
    } else {
      renderMcpStatus(probe.mcp || null);
    }
  } catch (error) {
    setSaveError(error.message);
    if (mode === 'blender') $('scanStatus').textContent = '';
  } finally {
    btn.disabled = false;
  }
}

// Stage an imported 3D mesh (.glb/.gltf/.obj) locally; upload is deferred until Step 3 render.
function handleMeshFile(file) {
  const name = file.name.toLowerCase();
  const validExt = name.endsWith('.glb') || name.endsWith('.gltf') || name.endsWith('.obj');
  if (!validExt) {
    $('sourceError').textContent = 'Choose a .glb, .gltf, or .obj mesh file.';
    $('sourceError').hidden = false;
    return;
  }
  if (file.size > 48 * 1024 * 1024) {
    $('sourceError').textContent = 'Choose a mesh file up to 48 MB.';
    $('sourceError').hidden = false;
    return;
  }
  $('sourceError').hidden = true;
  if (typeof inspiration.setPendingMesh === 'function') {
    inspiration.setPendingMesh(file);
  } else {
    inspiration.setUpload?.({filename: file.name, kind: 'mesh'});
    inspiration.setSourceLabel?.(file.name);
  }
  edit({sourceMode: 'mesh_import'});
}

function extractSwatches(compiled) {
  const candidates = [];
  const pushIfHex = val => {
    if (typeof val === 'string' && hexRe.test(val.trim())) candidates.push(val.trim().toLowerCase());
  };
  if (compiled?.set && typeof compiled.set === 'object') {
    for (const key of ['sweep', 'arch', 'trim', 'stone', 'base']) {
      pushIfHex(compiled.set[key]);
    }
  }
  if (Array.isArray(compiled?.swatches)) compiled.swatches.forEach(pushIfHex);
  if (Array.isArray(compiled?.colors)) compiled.colors.forEach(pushIfHex);
  if (compiled?.palette && typeof compiled.palette === 'object') {
    Object.values(compiled.palette).forEach(pushIfHex);
  }
  return [...new Set(candidates)].slice(0, 5);
}

async function compileCustomStyle() {
  const description = $('customStylePrompt').value.trim();
  const preview = $('customStylePreview');
  if (!description) {
    preview.textContent = 'Enter a style description first.';
    return;
  }
  $('previewCustomStyle').disabled = true;
  preview.textContent = 'Compiling style preview…';
  try {
    const res = await api('styles/compile', {description}, {requireStudio: false});
    const compiled = res.style || res;
    const mode = compiled.shading?.mode || compiled.mode || compiled.shader || compiled.lighting || 'custom';
    const swatches = extractSwatches(compiled);
    const nodes = [];

    const badge = document.createElement('span');
    badge.className = 'compiledMode';
    badge.textContent = mode;
    nodes.push(badge);

    if (swatches.length) {
      const strip = document.createElement('span');
      strip.className = 'compiledSwatches';
      for (const hex of swatches) {
        const dot = document.createElement('i');
        dot.style.background = hex;
        dot.title = hex;
        strip.appendChild(dot);
      }
      nodes.push(strip);
    }

    const note = compiled.name || compiled.summary || compiled.label || compiled.note || '';
    if (note) {
      const text = document.createElement('span');
      text.textContent = note;
      nodes.push(text);
    }
    preview.replaceChildren(...nodes);
  } catch (error) {
    preview.textContent = error.message;
  } finally {
    $('previewCustomStyle').disabled = false;
  }
}

async function saveCustomStylePreset() {
  const description = $('customStylePrompt').value.trim();
  const name = $('customStyleName').value.trim();
  const preview = $('customStylePreview');
  if (!name || !description) {
    preview.textContent = 'Provide both a style description and a preset name.';
    return;
  }
  $('saveCustomStyle').disabled = true;
  try {
    const res = await api('styles/save', {name, description}, {requireStudio: false});
    let styles = Array.isArray(res.styles) ? res.styles : null;
    if (!styles) {
      const fresh = await api('studio');
      styles = fresh.styles;
      if (snapshot) snapshot.styles = styles;
    } else if (snapshot) {
      snapshot.styles = styles;
    }
    populateStyles(styles);
    const savedId = res.style?.id || res.saved?.id || res.id || name;
    setSelectValue($('style'), savedId, name);
    setSelectValue($('inspirationStyle'), $('style').value);
    $('customStyleName').value = '';
    preview.textContent = 'Saved preset "' + name + '".';
    syncCustomStyleUI();
  } catch (error) {
    preview.textContent = error.message;
  } finally {
    $('saveCustomStyle').disabled = false;
  }
}

// Launch and install actions use the saved runtime, never a not-yet-saved draft.
function blenderPathSaved() {
  if ($('blenderPath').value.trim() === runtimeDefaultsFrom(snapshot).blenderPath) return true;
  setSaveError('Save the new Blender version first to use it for launching and installing the add-on.');
  return false;
}

async function launchBlender(withMcp, target) {
  setSaveError();
  if (!blenderPathSaved()) return;
  const btn = target === 'mcp' ? $('launchBlenderMcp') : $('launchBlender');
  const statusEl = target === 'mcp' ? $('mcpState') : $('scanStatus');
  btn.disabled = true;
  statusEl.textContent = 'Launching Blender…';
  try {
    const res = await api('blender/launch', {withMcp}, {requireStudio: false});
    if (res?.addonError) {
      statusEl.textContent = `Warning: ${res.addonError}${res.addonHint ? ' ' + res.addonHint : ''}`;
    } else {
      const detail = res.message || (res.pid ? `Launched Blender (PID ${res.pid}).` : 'Blender launched.');
      statusEl.textContent = detail;
    }
  } catch (error) {
    setSaveError(error.message);
    statusEl.textContent = error.message;
  } finally {
    btn.disabled = false;
  }
}

async function listMcpTools() {
  setSaveError();
  const listEl = $('mcpToolsList');
  $('listMcpTools').disabled = true;
  listEl.hidden = false;
  listEl.textContent = 'Querying MCP tools…';
  try {
    const res = await api('mcp/tools', runtimePayloadFrom(collectRuntimeDraft()), {requireStudio: false});
    const tools = Array.isArray(res.tools) ? res.tools : [];
    const nodes = [];
    if (tools.length) {
      const chips = document.createElement('div');
      chips.className = 'mcpToolChips';
      for (const tool of tools) {
        const chip = document.createElement('span');
        chip.className = 'mcpToolChip';
        chip.textContent = typeof tool === 'string' ? tool : (tool.name || JSON.stringify(tool));
        chips.appendChild(chip);
      }
      nodes.push(chips);
    } else {
      const empty = document.createElement('small');
      empty.textContent = res.error || res.message || 'No MCP tools returned.';
      nodes.push(empty);
    }
    const sceneSource = res.sceneInfo ?? res.scene;
    const summaryText = typeof sceneSource === 'string'
      ? sceneSource
      : (sceneSource ? JSON.stringify(sceneSource) : (res.summary || ''));
    if (summaryText) {
      const summary = document.createElement('div');
      summary.className = 'mcpSceneSummary';
      summary.textContent = summaryText;
      nodes.push(summary);
    }
    listEl.replaceChildren(...nodes);
  } catch (error) {
    setSaveError(error.message);
    listEl.textContent = error.message;
  } finally {
    $('listMcpTools').disabled = false;
  }
}

async function syncToLiveMcp() {
  if ($('syncMcp').disabled) return;
  const preview = snapshot?.job?.preview;
  saving = true;
  liveSyncLocal = {preview, pending: true};
  update();
  $('message').classList.remove('failed');
  $('message').textContent = 'Opening the render scene in Blender…';
  try {
    const res = await api('mcp/sync', {
      projectName: $('projectName').value.trim() || snapshot?.runtime?.projectName || 'Courier'
    }, {requireStudio: false});
    const synced = res.synced !== false && !res.error;
    liveSyncLocal = {preview, synced, error: res.error || null};
    $('message').textContent = res.message || res.error || 'Opened in Blender.';
  } catch (error) {
    liveSyncLocal = {preview, synced: false, error: error.message};
    $('message').classList.add('failed');
    $('message').textContent = error.message;
  } finally {
    saving = false;
    update();
  }
}

// Inline header project name edits save cleanly to runtime.json on blur/Enter.
async function commitHeaderProjectName() {
  if (!snapshot) return;
  const fallback = snapshot.runtime?.projectName || 'Courier';
  const next = $('projectName').value.trim() || fallback;
  $('projectName').value = next;
  if (next === fallback) return;
  try {
    const nextRuntime = {...runtimeDefaultsFrom(snapshot), projectName: next};
    await saveRuntime(nextRuntime);
  } catch (error) {
    $('projectName').value = fallback;
    showError(error);
  }
}

$('projectName').onkeydown = event => {
  if (event.key === 'Enter') {
    event.preventDefault();
    $('projectName').blur();
  } else if (event.key === 'Escape') {
    $('projectName').value = snapshot?.runtime?.projectName || 'Courier';
    $('projectName').blur();
  }
};
$('projectName').onblur = commitHeaderProjectName;

$('pickFile').onclick = () => $('sourceFile').click();
$('pickMesh').onclick = () => $('meshFile').click();
$('meshFile').onchange = () => {
  const file = $('meshFile').files[0];
  $('meshFile').value = '';
  if (file) handleMeshFile(file);
};
$('approve').onclick = () => {
  approved = {palette: direction.palette(), ...direction.proportions()};
  update();
  location.hash = 'studio';
};
$('retry').onclick = refresh;

$('directionNotes').oninput = event => edit({prompt: event.target.value});

$('sampleColorPicker').oninput = event => edit({accent: event.target.value});
$('sampleColorHex').oninput = () => {
  const raw = $('sampleColorHex').value.trim();
  if (hexRe.test(raw)) {
    $('sampleColorHex').removeAttribute('aria-invalid');
    edit({accent: raw.toLowerCase()});
  } else {
    $('sampleColorHex').setAttribute('aria-invalid', 'true');
  }
};
const commitSampleHex = () => {
  const raw = $('sampleColorHex').value.trim();
  const normalized = hexRe.test(raw) ? raw.toLowerCase() : (bareHexRe.test(raw) ? '#' + raw.toLowerCase() : null);
  if (normalized) {
    $('sampleColorHex').value = normalized;
    $('sampleColorHex').removeAttribute('aria-invalid');
    if (normalized !== direction.palette().accent) edit({accent: normalized});
  } else {
    $('sampleColorHex').value = direction.palette().accent || '';
    $('sampleColorHex').removeAttribute('aria-invalid');
  }
};
$('sampleColorHex').onblur = commitSampleHex;
$('sampleColorHex').onkeydown = event => {
  if (event.key === 'Enter') {
    event.preventDefault();
    commitSampleHex();
    $('sampleColorHex').blur();
  } else if (event.key === 'Escape') {
    $('sampleColorHex').value = direction.palette().accent || '';
    $('sampleColorHex').removeAttribute('aria-invalid');
    $('sampleColorHex').blur();
  }
};

$('inspirationStyle').onchange = event => {
  $('style').value = event.target.value;
  syncCustomStyleUI();
};
$('style').onchange = event => {
  $('inspirationStyle').value = event.target.value;
  syncCustomStyleUI();
};
$('inspirationDetail').onchange = event => { $('detail').value = event.target.value; };
$('detail').onchange = event => { $('inspirationDetail').value = event.target.value; };
$('sourceMode').onchange = () => {
  update();
  direction.syncSource?.();
  window.isolate?.refresh?.();
  syncReferenceCaption();
};

$('resPreset').onchange = () => {
  const dims = RES_PRESETS[$('resPreset').value];
  if (dims) {
    $('resX').value = dims[0];
    $('resY').value = dims[1];
  }
};
$('resX').oninput = syncResPresetFromWH;
$('resY').oninput = syncResPresetFromWH;
$('swapRes').onclick = () => {
  const prevX = $('resX').value;
  $('resX').value = $('resY').value;
  $('resY').value = prevX;
  syncResPresetFromWH();
};

$('qualityPreset').onchange = () => {
  const preset = QUALITY_PRESETS[$('qualityPreset').value];
  if (!preset) return;
  $('samples').value = preset.samples;
  $('maxBounces').value = preset.maxBounces;
  $('adaptiveThreshold').value = preset.adaptiveThreshold;
  $('sharpen').value = preset.sharpen;
};

$('cameraType').onchange = syncCameraControls;
$('dofEnabled').onchange = syncCameraControls;
$('backgroundMode').onchange = () => {
  $('transparentBg').checked = $('backgroundMode').value === 'transparent';
  syncBackgroundControls();
};
$('transparentBg').onchange = () => {
  if ($('transparentBg').checked) $('backgroundMode').value = 'transparent';
  else if ($('backgroundMode').value === 'transparent') $('backgroundMode').value = 'studio';
  syncBackgroundControls();
};
$('bgColor').oninput = syncBackgroundControls;
$('bgColorTop').oninput = syncBackgroundControls;
document.querySelectorAll('.bgPresetChip').forEach(btn => {
  btn.onclick = () => {
    if (btn.dataset.bgBottom) $('bgColor').value = btn.dataset.bgBottom.toLowerCase();
    if (btn.dataset.bgTop) $('bgColorTop').value = btn.dataset.bgTop.toLowerCase();
    syncBackgroundControls();
  };
});
$('chooseBgImage').onclick = () => $('bgImageFile').click();
$('bgImageFile').onchange = () => {
  const file = $('bgImageFile').files[0];
  $('bgImageFile').value = '';
  if (file) handleBgImageFile(file);
};
$('clearBgImage').onclick = () => {
  bgUploadSeq += 1;
  bgUploadId = '';
  bgUploadName = '';
  bgUploadPromise = null;
  setBgThumb('');
  setBgImageStatus('No background image selected.');
  syncBackgroundControls();
};
$('bgImageThumb').onerror = () => {
  setBgThumb('');
  setBgImageStatus('Saved background image unavailable.', 'error');
  syncBackgroundControls();
};

$('previewCustomStyle').onclick = compileCustomStyle;
$('saveCustomStyle').onclick = saveCustomStylePreset;

$('slider').oninput = event => { $('angle').value = event.target.value; syncYawTicks(); };
$('angle').oninput = event => { $('slider').value = event.target.value; syncYawTicks(); };
document.querySelectorAll('[data-angle]').forEach(button => {
  button.onclick = () => { $('angle').value = $('slider').value = button.dataset.angle; syncYawTicks(); };
});

$('controls').onsubmit = event => {
  event.preventDefault();
  render(false);
};
// Expand collapsed sections before native validation bubbles appear.
$('controls').addEventListener('invalid', event => {
  const section = event.target.closest('details.ctrlSection');
  if (section) section.open = true;
}, true);
$('swap').onclick = () => render(true);
// Accessories: an explicit cap toggle is remembered per source kind and reopens review.
$('equipped').onchange = () => {
  const sourceMode = $('sourceMode').value;
  capChoice[sourceMode] = $('equipped').checked;
  capSourceMode = sourceMode;
  edit();
};
$('capSocket').onchange = () => edit();
$('syncMcp').onclick = syncToLiveMcp;
$('liveSyncRetry').onclick = syncToLiveMcp;
$('openBlenderGate').onclick = openBlenderFromGate;
$('mcpGateSettings').onclick = () => openMenu('connection');

$('image').onload = event => {
  const image = event.target;
  $('dimensions').textContent = image.naturalWidth + ' × ' + image.naturalHeight;
  $('hint').hidden = true;
  image.hidden = $('expandPreview').hidden = false;
};
$('image').onerror = () => showError(new Error('Could not load the rendered image.'));
$('expandPreview').onclick = () => {
  zoom.querySelector('img').src = $('image').src;
  zoom.showModal();
};
$('closeZoom').onclick = () => zoom.close();
zoom.onclick = event => { if (event.target === zoom) zoom.close(); };

$('openSettings').onclick = () => openMenu('general');
if ($('openSetup')) {
  $('openSetup').onclick = () => {
    if (prefs.open) prefs.close();
    window.setupWizard?.open();
  };
}
if ($('openSetupWizard')) {
  $('openSetupWizard').onclick = () => {
    if (prefs.open) prefs.close();
    window.setupWizard?.open();
  };
}
if ($('appMcpWallSetup')) {
  $('appMcpWallSetup').onclick = () => window.setupWizard?.open();
}
if ($('appMcpWallLaunch')) {
  $('appMcpWallLaunch').onclick = openBlenderFromGate;
}
if ($('appMcpWallSettings')) {
  $('appMcpWallSettings').onclick = () => openMenu('connection');
}
document.querySelectorAll('[data-menu]').forEach(button => {
  button.onclick = () => openMenu(button.dataset.menu);
});
$('theme').onchange = event => {
  document.documentElement.dataset.theme = event.target.value;
  updateDirtyIndicator();
};

$('prefs').addEventListener('input', updateDirtyIndicator);
$('prefs').addEventListener('change', updateDirtyIndicator);
$('blenderPath').addEventListener('input', () => renderInstallations(snapshot?.installations || []));
if ($('blenderSelect')) {
  $('blenderSelect').onchange = () => {
    $('blenderPath').value = $('blenderSelect').value;
    renderInstallations(snapshot?.installations || []);
    updateDirtyIndicator();
  };
}

$('browseBlender').onclick = () => pickExecutable('blender', $('blenderPath'), 'Select Blender executable');
$('clearBlenderPath').onclick = () => {
  $('blenderPath').value = '';
  renderInstallations(snapshot?.installations || []);
  updateDirtyIndicator();
};
$('scanBlender').onclick = () => runProbe('blender');
$('launchBlender').onclick = () => launchBlender(true, 'blender');

$('browseMcp').onclick = () => pickExecutable('mcp', $('mcpCommand'), 'Select Blender MCP command');
if ($('installMcpAddonSettings')) {
  $('installMcpAddonSettings').onclick = async () => {
    setSaveError();
    if (!blenderPathSaved()) return;
    $('mcpState').textContent = 'Installing bundled MCP add-on…';
    const result = await window.setupWizard.installAddon(undefined, {manual: true});
    if (!result?.ok) setSaveError(result?.message || 'Check the selected Blender version and retry.');
    $('mcpState').textContent = result?.message || 'MCP installation interrupted.';
  };
}
$('testMcp').onclick = () => runProbe('mcp');
$('listMcpTools').onclick = listMcpTools;
$('launchBlenderMcp').onclick = () => launchBlender(true, 'mcp');

$('prefs').onsubmit = event => {
  event.preventDefault();
  persistSettings({closeAfter: true});
};
$('saveOnly').onclick = () => persistSettings({closeAfter: false});

// Ensure invalid controls inside hidden tabs switch to their tab before reporting validity.
$('prefs').addEventListener('invalid', event => {
  const page = event.target.closest('[data-page]')?.dataset.page;
  if (page) openMenu(page);
}, true);

$('closeSettings').onclick = $('cancel').onclick = () => prefs.close();
prefs.onclose = () => {
  if (snapshot?.settings?.theme) {
    document.documentElement.dataset.theme = snapshot.settings.theme;
  }
  if (location.hash === '#settings') {
    const fallback = snapshot?.job?.rendered ? 'studio' : 'inspiration';
    history.replaceState(null, '', '#' + (steps.includes(currentStep) ? currentStep : fallback));
  }
};

$('collapse').onclick = () => {
  const collapsed = document.body.classList.toggle('collapsed');
  $('collapse').textContent = collapsed ? '»' : '«';
  $('collapse').setAttribute('aria-label', collapsed ? 'Expand steps' : 'Collapse steps');
};

window.addEventListener('keydown', event => {
  if (zoom.open || $('setupSplash')?.open) return;
  if (prefs.open) {
    if (event.ctrlKey && event.key === 'Enter') {
      event.preventDefault();
      persistSettings({closeAfter: event.shiftKey});
      return;
    }
    if (event.ctrlKey && event.key === ',') {
      event.preventDefault();
      prefs.close();
      return;
    }
    return;
  }
  if (event.ctrlKey && event.key === ',') {
    event.preventDefault();
    openMenu('general');
  } else if (event.altKey && /^[123]$/.test(event.key)) {
    event.preventDefault();
    location.hash = steps[Number(event.key) - 1];
  } else if (event.ctrlKey && event.key.toLowerCase() === 'b' && document.activeElement?.tagName !== 'INPUT' && document.activeElement?.tagName !== 'TEXTAREA') {
    event.preventDefault();
    $('collapse').click();
  }
});

window.addEventListener('hashchange', navigate);
navigate();
refresh();
