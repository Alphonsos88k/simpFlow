'use strict';

// Edit the palette (courier drawing or sampled inspiration image), proportions, and
// mutually-exclusive local reference pockets.
const direction = (() => {
  const labels = {
    ink: 'Body and wings',
    cream: 'Face and belly',
    orange: 'Beak and feet',
    accent: 'Cap and flap',
    leather: 'Satchel and strap'
  };
  // Same five recipe keys, described in plain words when the colours come from an image.
  const imageLabels = {
    ink: 'Main dark',
    cream: 'Main light',
    orange: 'Warm accent',
    accent: 'Cap & highlight',
    leather: 'Secondary'
  };
  const imageModes = new Set(['image_sculpt', 'ai_endpoint']);
  const hex = /^#[0-9a-f]{6}$/i;
  const bareHex = /^[0-9a-f]{6}$/i;
  const formats = ['image/png', 'image/jpeg', 'image/webp'];
  const maxBytes = 16 * 1024 * 1024;
  const defaultTweakStatus = 'Drop or add PNG, JPEG or WebP images (up to 16 MB) — stays on this computer';
  const defaultPivotStatus = 'Drop or add PNG, JPEG or WebP images (up to 16 MB) — stays on this computer';
  const slots = new Map();
  const tweakImages = [];
  const pivotImages = [];

  let svgEl, widthInput, heightInput, widthVal, heightVal;
  let tweakPocket, tweakFiles, addTweak, clearTweak, tweakList, tweakStatus;
  let pivotPocket, pivotFiles, addPivot, clearPivot, pivotList, pivotStatus, pivotPreviewStrip;
  let notifyChange = () => {};
  let tweakError = '', pivotError = '';

  // Image-source state. `view` is what the stage shows; `autoPalette` is the last sampled palette,
  // so "edited by hand" simply means the live palette no longer matches it.
  let view = 'courier';
  let sourceImage = null, sourceUrl = '', sourceName = '';
  let cutout = null, cutoutToken = 0;
  let autoPalette = null, sampledSwatches = [];
  let drawingEl, imageStage, imageEl, emptyEl, stripEl, titleEl, metaEl;
  let paletteTitle, paletteState, resampleBtn;

  function clampScale(value) {
    const num = Number(value);
    if (!Number.isFinite(num)) return 1;
    return Math.round(Math.min(1.35, Math.max(0.75, num)) * 100) / 100;
  }

  // Normalize valid #rrggbb or 6-digit hex strings; return null otherwise.
  function normalizeHex(raw) {
    if (typeof raw !== 'string') return null;
    const trimmed = raw.trim();
    if (hex.test(trimmed)) return trimmed.toLowerCase();
    if (bareHex.test(trimmed)) return '#' + trimmed.toLowerCase();
    return null;
  }

  function validateImage(file) {
    if (!formats.includes(file.type)) return 'Choose a PNG, JPEG or WebP image.';
    if (file.size > maxBytes) return 'Choose an image up to 16 MB.';
    return '';
  }

  function readDataUrl(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ''));
      reader.onerror = () => reject(new Error('Could not read the selected file.'));
      reader.readAsDataURL(file);
    });
  }

  // Keep a separate snapshot so later edits cannot change an approved palette.
  function palette() {
    return Object.fromEntries([...slots].map(([key, slot]) => [key, slot.input.value]));
  }

  function proportions() {
    return {
      widthScale: clampScale(widthInput ? widthInput.value : 1),
      heightScale: clampScale(heightInput ? heightInput.value : 1)
    };
  }

  function applyScalePreview() {
    const {widthScale, heightScale} = proportions();
    const transform = `scale(${widthScale}, ${heightScale})`;
    if (svgEl) svgEl.style.transform = transform;
    if (imageEl) imageEl.style.transform = transform;
  }

  function setProportions(values) {
    if (!widthInput || !heightInput) return;
    const nextW = values?.widthScale !== undefined ? clampScale(values.widthScale) : proportions().widthScale;
    const nextH = values?.heightScale !== undefined ? clampScale(values.heightScale) : proportions().heightScale;
    widthInput.value = String(nextW);
    heightInput.value = String(nextH);
    if (widthVal) widthVal.textContent = nextW.toFixed(2) + '×';
    if (heightVal) heightVal.textContent = nextH.toFixed(2) + '×';
    applyScalePreview();
  }

  // Apply only the supplied channels. Loading an existing palette is silent.
  function setPalette(colors) {
    for (const [key, slot] of slots) {
      const color = normalizeHex(colors?.[key]);
      if (!color) continue;
      slot.input.value = color;
      if (document.activeElement !== slot.hexInput || slot.hexInput.value.toLowerCase() !== color) {
        slot.hexInput.value = color;
      }
      slot.hexInput.removeAttribute('aria-invalid');
      for (const node of slot.nodes) node.setAttribute('fill', color);
    }
    renderPaletteState();
  }

  function defaults() {
    return Object.fromEntries([...slots].map(([key, slot]) => [key, slot.original]));
  }

  function samePalette(a, b) {
    if (!a || !b) return false;
    return [...slots.keys()].every(key => String(a[key]).toLowerCase() === String(b[key]).toLowerCase());
  }

  // Hand edits = the live palette differs from what we last applied automatically.
  function handEdited() {
    if (view === 'image' && autoPalette) return !samePalette(palette(), autoPalette);
    return !samePalette(palette(), defaults());
  }

  // Apply a palette chosen by the app (sampling, source switch); report whether anything changed.
  function applyPalette(colors) {
    const before = palette();
    setPalette(colors);
    return !samePalette(before, palette());
  }

  // Restore all five colors and default proportions (1.0 / 1.0).
  function reset() {
    setPalette(Object.fromEntries([...slots].map(([key, slot]) => [key, slot.original])));
    for (const slot of slots.values()) {
      slot.hexInput.value = slot.original.toLowerCase();
      slot.hexInput.removeAttribute('aria-invalid');
    }
    setProportions({widthScale: 1, heightScale: 1});
  }

  function makeThumbWrap(item, onRemove, showPivotBadge) {
    const wrap = document.createElement('div');
    wrap.className = 'pocketThumbWrap';
    wrap.tabIndex = 0;
    wrap.setAttribute('role', 'button');
    wrap.setAttribute('aria-label', 'Click to remove ' + item.name);

    const img = document.createElement('img');
    img.src = item.url;
    img.alt = item.name;

    const overlay = document.createElement('span');
    overlay.className = 'removeOverlay';
    overlay.textContent = 'Click to remove';

    wrap.append(img, overlay);
    if (showPivotBadge) {
      const badge = document.createElement('span');
      badge.className = 'pivotBadge';
      badge.textContent = 'Pivot';
      wrap.append(badge);
    }

    wrap.onclick = event => {
      event.stopPropagation();
      onRemove();
    };
    wrap.onkeydown = event => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        event.stopPropagation();
        onRemove();
      }
    };
    return wrap;
  }

  function renderPivotPreview() {
    if (!pivotPreviewStrip) return;
    if (!pivotImages.length) {
      pivotPreviewStrip.hidden = true;
      pivotPreviewStrip.replaceChildren();
      return;
    }
    const tag = document.createElement('span');
    tag.className = 'pivotActiveTag';
    tag.textContent = 'Complete Pivot Active';

    const thumbs = pivotImages.map(item => {
      const img = document.createElement('img');
      img.src = item.url;
      img.alt = item.name;
      return img;
    });

    pivotPreviewStrip.hidden = false;
    pivotPreviewStrip.replaceChildren(tag, ...thumbs);
  }

  function renderTweakList() {
    if (!tweakList) return;
    if (!tweakImages.length) {
      const empty = document.createElement('div');
      empty.className = 'pocketEmpty';
      empty.textContent = 'No style tweak images added.';
      tweakList.replaceChildren(empty);
      return;
    }
    const cards = tweakImages.map((item, index) => {
      const card = document.createElement('div');
      card.className = 'pocketCard tweakCard';

      const removeItem = () => {
        URL.revokeObjectURL(item.url);
        tweakImages.splice(index, 1);
        tweakError = '';
        renderPockets();
        notifyChange();
      };

      const thumbWrap = makeThumbWrap(item, removeItem, false);

      const meta = document.createElement('div');
      meta.className = 'pocketMeta';
      const top = document.createElement('div');
      top.className = 'line';
      const title = document.createElement('span');
      title.className = 'pocketName';
      title.textContent = item.name;
      const readout = document.createElement('code');
      readout.textContent = item.weight + '%';
      top.append(title, readout);

      const slider = document.createElement('input');
      slider.type = 'range';
      slider.min = '0';
      slider.max = '100';
      slider.step = '5';
      slider.value = String(item.weight);
      slider.setAttribute('aria-label', item.name + ' tweak strength');

      const stop = event => event.stopPropagation();
      slider.addEventListener('click', stop);
      slider.addEventListener('pointerdown', stop);
      slider.addEventListener('mousedown', stop);
      slider.addEventListener('touchstart', stop, {passive: true});
      slider.oninput = event => {
        event.stopPropagation();
        item.weight = Number(slider.value);
        readout.textContent = item.weight + '%';
        notifyChange();
      };

      meta.append(top, slider);

      const removeBtn = document.createElement('button');
      removeBtn.type = 'button';
      removeBtn.className = 'pocketRemove';
      removeBtn.textContent = '✕';
      removeBtn.title = 'Remove ' + item.name;
      removeBtn.setAttribute('aria-label', 'Remove ' + item.name);
      removeBtn.onclick = removeItem;

      card.append(thumbWrap, meta, removeBtn);
      return card;
    });
    tweakList.replaceChildren(...cards);
  }

  function renderPivotList() {
    if (!pivotList) return;
    if (!pivotImages.length) {
      const empty = document.createElement('div');
      empty.className = 'pocketEmpty';
      empty.textContent = 'No pivot images added.';
      pivotList.replaceChildren(empty);
      return;
    }
    const cards = pivotImages.map((item, index) => {
      const card = document.createElement('div');
      card.className = 'pocketCard pivotCard';

      const removeItem = () => {
        URL.revokeObjectURL(item.url);
        pivotImages.splice(index, 1);
        pivotError = '';
        renderPockets();
        notifyChange();
      };

      const thumbWrap = makeThumbWrap(item, removeItem, true);

      const meta = document.createElement('div');
      meta.className = 'pocketMeta';
      const title = document.createElement('span');
      title.className = 'pocketName';
      title.textContent = item.name;
      meta.append(title);

      const removeBtn = document.createElement('button');
      removeBtn.type = 'button';
      removeBtn.className = 'pocketRemove';
      removeBtn.textContent = '✕';
      removeBtn.title = 'Remove ' + item.name;
      removeBtn.setAttribute('aria-label', 'Remove ' + item.name);
      removeBtn.onclick = event => {
        event.stopPropagation();
        removeItem();
      };

      // Clicking anywhere on the pivot card removes it immediately.
      card.onclick = removeItem;
      card.append(thumbWrap, meta, removeBtn);
      return card;
    });
    pivotList.replaceChildren(...cards);
  }

  // Enforce strict either/or mutual exclusion between Style Tweak and Pivot Folder.
  function renderPockets() {
    const hasTweak = tweakImages.length > 0;
    const hasPivot = pivotImages.length > 0;

    if (tweakPocket) {
      tweakPocket.classList.toggle('locked', hasPivot);
      tweakPocket.setAttribute('aria-disabled', String(hasPivot));
      if (hasPivot) tweakPocket.classList.remove('dragover');
    }
    if (addTweak) addTweak.disabled = hasPivot;
    if (tweakFiles) tweakFiles.disabled = hasPivot;
    if (clearTweak) clearTweak.disabled = hasPivot || !hasTweak;
    if (tweakStatus) {
      tweakStatus.textContent = hasPivot
        ? 'Disabled — remove Pivot images to unlock Style Tweak'
        : (tweakError || (hasTweak ? `${tweakImages.length} style tweak image${tweakImages.length === 1 ? '' : 's'} staged locally` : defaultTweakStatus));
    }

    if (pivotPocket) {
      pivotPocket.classList.toggle('locked', hasTweak);
      pivotPocket.setAttribute('aria-disabled', String(hasTweak));
      if (hasTweak) pivotPocket.classList.remove('dragover');
    }
    if (addPivot) addPivot.disabled = hasTweak;
    if (pivotFiles) pivotFiles.disabled = hasTweak;
    if (clearPivot) clearPivot.disabled = hasTweak || !hasPivot;
    if (pivotStatus) {
      pivotStatus.textContent = hasTweak
        ? 'Disabled — remove Style Tweak images to unlock Pivot'
        : (pivotError || (hasPivot ? `${pivotImages.length} pivot image${pivotImages.length === 1 ? '' : 's'} staged locally` : defaultPivotStatus));
    }

    renderTweakList();
    renderPivotList();
    renderPivotPreview();
  }

  function addPocketFiles(kind, fileList) {
    if (kind === 'tweak' && pivotImages.length > 0) return;
    if (kind === 'pivot' && tweakImages.length > 0) return;

    const target = kind === 'tweak' ? tweakImages : pivotImages;
    let error = '';
    let added = false;
    for (const file of fileList) {
      const problem = validateImage(file);
      if (problem) {
        error = problem;
        continue;
      }
      target.push({
        file,
        name: file.name,
        weight: kind === 'tweak' ? 50 : 100,
        url: URL.createObjectURL(file),
        assetId: null,
        uploaded: null
      });
      added = true;
    }

    if (kind === 'tweak') tweakError = error;
    else pivotError = error;
    renderPockets();
    if (added) notifyChange();
  }

  function clearList(list) {
    if (!list.length) return false;
    for (const item of list) URL.revokeObjectURL(item.url);
    list.length = 0;
    return true;
  }

  function clearPockets() {
    const changed = clearList(tweakImages) || clearList(pivotImages);
    tweakError = '';
    pivotError = '';
    renderPockets();
    if (changed) notifyChange();
  }

  function bindDropZone(zone, kind) {
    if (!zone) return;
    const isLocked = () => (kind === 'tweak' ? pivotImages.length > 0 : tweakImages.length > 0);
    zone.addEventListener('dragenter', event => {
      event.preventDefault();
      if (!isLocked()) zone.classList.add('dragover');
    });
    zone.addEventListener('dragover', event => {
      event.preventDefault();
      if (!isLocked()) zone.classList.add('dragover');
    });
    zone.addEventListener('dragleave', event => {
      if (!zone.contains(event.relatedTarget)) zone.classList.remove('dragover');
    });
    zone.addEventListener('drop', event => {
      event.preventDefault();
      zone.classList.remove('dragover');
      if (isLocked()) return;
      const files = [...(event.dataTransfer?.files || [])];
      if (files.length) addPocketFiles(kind, files);
    });
  }

  function getPockets() {
    const hasPivot = pivotImages.length > 0;
    const hasTweak = tweakImages.length > 0;
    const directionMode = hasPivot ? 'pivot' : (hasTweak ? 'tweak' : 'none');
    return {
      directionMode,
      tweakImages: tweakImages.map(({name, weight}) => ({name, weight})),
      pivotImages: pivotImages.map(item => {
        const entry = {name: item.name, weight: 100};
        if (item.assetId) entry.assetId = item.assetId;
        return entry;
      }),
      hasPivot,
      hasTweak
    };
  }

  // Upload the first Pivot image once when Step 3 Render explicitly requests it.
  async function ensurePivotUploaded() {
    if (!pivotImages.length) return null;
    const first = pivotImages[0];
    if (first.assetId && first.uploaded) return {...first.uploaded};

    const dataUrl = await readDataUrl(first.file);
    const response = await fetch('/api/upload', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({filename: first.name, dataUrl})
    });
    const data = await response.json().catch(() => null);
    if (!response.ok || !data || !(data.assetId || data.id)) {
      throw new Error(data?.error || 'Could not upload pivot image.');
    }
    const asset = {
      assetId: data.assetId || data.id,
      filename: data.filename || first.name,
      url: data.url || ''
    };
    first.assetId = asset.assetId;
    first.uploaded = asset;
    return {...asset};
  }

  // Bind by original fill once so two channels may share a color and diverge again.
  function makeSwatch(svg, key, name, onChange) {
    const original = svg.querySelector('#' + key)?.getAttribute('fill');
    if (!hex.test(original)) throw new Error('Missing courier color for ' + name);
    const nodes = svg.querySelectorAll('[fill="' + original + '"]');

    const row = document.createElement('div');
    row.className = 'swatchRow';

    const input = document.createElement('input');
    input.type = 'color';
    input.id = 'swatch_' + key;
    input.name = key;
    input.setAttribute('aria-label', name + ' color picker');

    const label = document.createElement('label');
    label.htmlFor = input.id;
    label.textContent = name;

    const hexInput = document.createElement('input');
    hexInput.type = 'text';
    hexInput.className = 'hexInput';
    hexInput.maxLength = 7;
    hexInput.spellcheck = false;
    hexInput.autocomplete = 'off';
    hexInput.setAttribute('aria-label', name + ' hex');

    row.append(input, label, hexInput);
    slots.set(key, {original: original.toLowerCase(), nodes, input, hexInput, label});

    input.oninput = () => {
      setPalette({[key]: input.value});
      onChange();
    };

    hexInput.oninput = () => {
      const val = hexInput.value.trim();
      if (hex.test(val)) {
        const lower = val.toLowerCase();
        if (lower !== input.value) {
          setPalette({[key]: lower});
          onChange();
        } else {
          hexInput.removeAttribute('aria-invalid');
        }
      } else {
        hexInput.setAttribute('aria-invalid', 'true');
      }
    };

    const commitHex = () => {
      const normalized = normalizeHex(hexInput.value);
      if (normalized) {
        const changed = normalized !== input.value;
        hexInput.value = normalized;
        setPalette({[key]: normalized});
        if (changed) onChange();
      } else {
        hexInput.value = input.value;
        hexInput.removeAttribute('aria-invalid');
      }
    };

    hexInput.onblur = commitHex;
    hexInput.onkeydown = event => {
      if (event.key === 'Enter') {
        event.preventDefault();
        commitHex();
        hexInput.blur();
      } else if (event.key === 'Escape') {
        hexInput.value = input.value;
        hexInput.removeAttribute('aria-invalid');
        hexInput.blur();
      }
    };

    return row;
  }

  // ---- Image source view -------------------------------------------------------------

  function currentMode() {
    return document.getElementById('sourceMode')?.value || 'courier';
  }

  function sampler() {
    return typeof inspiration !== 'undefined' && typeof inspiration.samplePalette === 'function'
      ? inspiration.samplePalette
      : null;
  }

  // Small status chip beside the palette heading: Sampled / Edited.
  function renderPaletteState() {
    if (!paletteState) return;
    let text = '';
    if (view === 'image' && autoPalette) text = handEdited() ? 'Edited by hand' : 'Sampled from image';
    else if (view === 'courier' && handEdited()) text = 'Edited';
    paletteState.textContent = text;
    paletteState.hidden = !text;
    paletteState.dataset.state = text.startsWith('Sampled') ? 'auto' : 'manual';
  }

  function relabel() {
    const names = view === 'image' ? imageLabels : labels;
    for (const [key, slot] of slots) {
      const name = names[key];
      // help.js wraps label text in .helpText beside its "?" marker; rename only the text.
      const host = slot.label.querySelector('.helpText') || slot.label;
      if (host.textContent !== name) host.textContent = name;
      slot.input.setAttribute('aria-label', name + ' color picker');
      slot.hexInput.setAttribute('aria-label', name + ' hex');
    }
    if (paletteTitle) paletteTitle.textContent = view === 'image' ? 'Image colours' : 'Courier colours';
  }

  // Readable label colour on top of an arbitrary chip.
  function inkFor(color) {
    const n = parseInt(color.slice(1), 16);
    const luma = 0.2126 * (n >> 16) + 0.7152 * ((n >> 8) & 255) + 0.0722 * (n & 255);
    return luma > 150 ? '#15120d' : '#f8f8f2';
  }

  function renderStrip() {
    if (!stripEl) return;
    const show = view === 'image' && sampledSwatches.length > 0;
    stripEl.hidden = !show;
    if (!show) return stripEl.replaceChildren();
    const tag = document.createElement('span');
    tag.className = 'paletteStripTag';
    tag.textContent = cutout ? 'Cutout palette' : 'Image palette';
    const chips = sampledSwatches.map(({hex: color, share}) => {
      const chip = document.createElement('span');
      chip.className = 'paletteChip';
      chip.style.background = color;
      chip.style.color = inkFor(color);
      chip.style.flexGrow = String(Math.max(0.06, share));
      const pct = Math.round(share * 100);
      const desc = `${color} · ${pct}% of the subject`;
      chip.title = desc;
      chip.setAttribute('role', 'img');
      chip.setAttribute('aria-label', desc);
      // Omit inline hex text on narrow swatches so codes never clip mid-character.
      if (share >= 0.14) {
        const code = document.createElement('code');
        code.textContent = color;
        chip.append(code);
      }
      return chip;
    });
    const band = document.createElement('div');
    band.className = 'paletteBand';
    band.append(...chips);
    stripEl.replaceChildren(tag, band);
  }

  // Coverage may arrive as a 0–1 fraction or a percentage.
  function coverageText(value) {
    if (!Number.isFinite(value) || value <= 0) return '';
    return ` · ${Math.round(value <= 1 ? value * 100 : value)}% of frame`;
  }

  // Show the penguin for courier/mesh sources, the image (or its cutout) for image sources.
  function renderView() {
    if (!drawingEl) return;
    const isImage = view === 'image';
    drawingEl.dataset.view = view;
    if (svgEl) svgEl.toggleAttribute('hidden', isImage);
    if (imageStage) imageStage.hidden = !isImage;
    const url = cutout?.url || sourceUrl;
    if (imageEl) {
      imageEl.hidden = !url;
      if (url && imageEl.getAttribute('src') !== url) imageEl.src = url;
      if (!url) imageEl.removeAttribute('src');
      imageEl.alt = sourceName ? (cutout ? 'Isolated subject from ' : 'Inspiration image ') + sourceName : 'Inspiration image';
    }
    if (emptyEl) emptyEl.hidden = !isImage || Boolean(url);
    if (titleEl) titleEl.textContent = isImage ? 'Inspiration' : 'Courier';
    if (metaEl) {
      if (!isImage) metaEl.textContent = '2D · Front';
      else if (!url) metaEl.textContent = 'No image yet';
      else if (cutout) metaEl.textContent = 'Isolated subject' + coverageText(cutout.coverage);
      else metaEl.textContent = 'Original image';
    }
    if (resampleBtn) {
      resampleBtn.hidden = !isImage;
      resampleBtn.disabled = !(cutout?.image || sourceImage) || !sampler();
    }
    relabel();
    renderStrip();
    renderPaletteState();
    applyScalePreview();
  }

  // Sample from the cutout when we have one, else the original image.
  function sampleCurrent() {
    const sample = sampler();
    const source = cutout?.image || sourceImage;
    return sample && source ? sample(source) : null;
  }

  // Store a sampled result; apply it to the swatches when `apply` is true. Returns "palette changed".
  function useSample(result, apply) {
    if (!result) return false;
    sampledSwatches = result.swatches || [];
    autoPalette = {...result.colors};
    return apply ? applyPalette(autoPalette) : false;
  }

  // Switch the stage between courier and image; restore or re-apply palettes on the way.
  function setView(next) {
    if (next === view) return false;
    let changed = false;
    if (view === 'image' && next === 'courier') {
      // Leaving the image: put the penguin colours back unless the user edited by hand.
      if (autoPalette && !handEdited()) changed = applyPalette(defaults());
    } else if (view === 'courier' && next === 'image') {
      // Coming back to an image whose sample was displaced by the courier defaults.
      if (autoPalette && samePalette(palette(), defaults())) changed = applyPalette(autoPalette);
    }
    view = next;
    return changed;
  }

  // Inspiration announces every committed source (fires before the app-wide change notifier).
  function onSource(event) {
    const detail = event.detail || {};
    const mode = detail.sourceMode || currentMode();
    cutout = null;
    ++cutoutToken;
    let changed = false;
    if (detail.image) {
      sourceImage = detail.image;
      sourceUrl = detail.url || detail.image.src || '';
      sourceName = detail.name || '';
      view = 'image';
      // A new image always wins over earlier hand edits.
      changed = useSample(detail.palette || sampleCurrent(), true);
    } else {
      changed = setView(imageModes.has(mode) ? 'image' : 'courier');
      sourceImage = null;
      sourceUrl = '';
      sourceName = '';
      autoPalette = null;
      sampledSwatches = [];
    }
    renderView();
    if (changed && !detail.willNotify) notifyChange();
  }

  // The 3D Source select changed by hand: swap the stage, keep the staged image for later.
  function onModeChange() {
    syncSource();
  }

  // Public: align the stage with #sourceMode (safe to call from app.update()).
  function syncSource(mode = currentMode()) {
    const changed = setView(imageModes.has(mode) ? 'image' : 'courier');
    renderView();
    if (changed) notifyChange();
    return changed;
  }

  // Noodle's isolate.js: detail = {uploadId, url, coverage} or null when the cutout is cleared.
  function onCutout(event) {
    const detail = event.detail;
    const token = ++cutoutToken;
    if (!detail || !detail.url) {
      if (!cutout) return;
      cutout = null;
      const changed = sourceImage ? useSample(sampleCurrent(), mayAutoApply()) : false;
      renderView();
      if (changed) notifyChange();
      return;
    }
    if (!sourceImage) return;
    const image = new Image();
    image.src = detail.url;
    image.decode().then(() => {
      if (token !== cutoutToken || !sourceImage) return;
      cutout = {uploadId: detail.uploadId || null, url: detail.url, coverage: Number(detail.coverage), image};
      const changed = useSample(sampleCurrent(), mayAutoApply());
      renderView();
      if (changed) notifyChange();
    }).catch(() => {});
  }

  // Automatic re-sampling only touches the swatches while the image is on stage and untouched.
  function mayAutoApply() {
    if (view !== 'image') return false;
    return !autoPalette || samePalette(palette(), autoPalette);
  }

  function resample() {
    const changed = useSample(sampleCurrent(), true);
    renderView();
    if (changed) notifyChange();
  }

  // Build the image stage next to the courier SVG, plus the swatch heading.
  function mountStage(svg) {
    drawingEl = document.getElementById('drawing');
    stripEl = document.getElementById('paletteStrip');
    titleEl = document.getElementById('drawingTitle');
    metaEl = document.getElementById('drawingMeta');
    resampleBtn = document.getElementById('resamplePalette');

    imageStage = document.createElement('div');
    imageStage.className = 'dirImageStage';
    imageStage.hidden = true;
    imageEl = document.createElement('img');
    imageEl.className = 'dirImage';
    imageEl.alt = 'Inspiration image';
    imageEl.decoding = 'async';
    imageEl.hidden = true;
    emptyEl = document.createElement('p');
    emptyEl.className = 'dirEmpty';
    emptyEl.textContent = 'Choose an inspiration image in Step 1 — its colours fill the palette.';
    imageStage.append(imageEl, emptyEl);
    drawingEl.replaceChildren(svg, imageStage);

    const head = document.createElement('div');
    head.className = 'swatchHead';
    paletteTitle = document.createElement('span');
    paletteTitle.className = 'sectionLabel';
    paletteTitle.textContent = 'Courier colours';
    paletteState = document.createElement('span');
    paletteState.className = 'paletteState';
    paletteState.hidden = true;
    head.append(paletteTitle, paletteState);
    return head;
  }

  // Load the trusted local template and mount the editor before accepting edits.
  async function init(onChange) {
    notifyChange = typeof onChange === 'function' ? onChange : () => {};
    const response = await fetch('/courier.svg');
    if (!response.ok) throw new Error('Could not load the courier drawing.');
    const svg = new DOMParser().parseFromString(await response.text(), 'image/svg+xml').documentElement;
    if (svg.localName !== 'svg') throw new Error('Invalid courier drawing.');
    svgEl = svg;
    slots.clear();

    widthInput = document.getElementById('widthScale');
    heightInput = document.getElementById('heightScale');
    widthVal = document.getElementById('widthScaleVal');
    heightVal = document.getElementById('heightScaleVal');

    const controls = Object.entries(labels).map(([key, name]) => makeSwatch(svg, key, name, notifyChange));
    const swatchHead = mountStage(svg);
    document.getElementById('swatches').replaceChildren(swatchHead, ...controls);
    reset();

    if (!init.bound) {
      init.bound = true;
      window.addEventListener('simpflow:source', onSource);
      window.addEventListener('simpflow:cutout', onCutout);
      document.getElementById('sourceMode')?.addEventListener('change', onModeChange);
    }
    if (resampleBtn) {
      resampleBtn.onclick = event => {
        event.preventDefault();
        resample();
      };
    }
    renderView();

    if (widthInput) {
      widthInput.oninput = () => {
        setProportions({widthScale: widthInput.value});
        notifyChange();
      };
    }
    if (heightInput) {
      heightInput.oninput = () => {
        setProportions({heightScale: heightInput.value});
        notifyChange();
      };
    }

    const resetPaletteBtn = document.getElementById('resetPalette');
    if (resetPaletteBtn) {
      resetPaletteBtn.onclick = event => {
        event.preventDefault();
        const props = proportions();
        const colorChanged = [...slots.values()].some(slot => slot.input.value !== slot.original);
        const scaleChanged = Math.abs(props.widthScale - 1) > 1e-4 || Math.abs(props.heightScale - 1) > 1e-4;
        reset();
        if (colorChanged || scaleChanged) notifyChange();
      };
    }

    // Bind Step 2 mutually-exclusive pockets (guarded if markup omits any optional element).
    tweakPocket = document.getElementById('tweakPocket');
    tweakFiles = document.getElementById('tweakFiles');
    addTweak = document.getElementById('addTweak');
    clearTweak = document.getElementById('clearTweak');
    tweakList = document.getElementById('tweakList');
    tweakStatus = document.getElementById('tweakStatus');

    pivotPocket = document.getElementById('pivotPocket');
    pivotFiles = document.getElementById('pivotFiles');
    addPivot = document.getElementById('addPivot');
    clearPivot = document.getElementById('clearPivot');
    pivotList = document.getElementById('pivotList');
    pivotStatus = document.getElementById('pivotStatus');
    pivotPreviewStrip = document.getElementById('pivotPreviewStrip');

    if (tweakFiles) {
      tweakFiles.accept = formats.join(',');
      tweakFiles.onchange = () => {
        const files = [...tweakFiles.files];
        tweakFiles.value = '';
        if (files.length) addPocketFiles('tweak', files);
      };
    }
    if (addTweak) {
      addTweak.onclick = () => {
        if (!pivotImages.length && tweakFiles) tweakFiles.click();
      };
    }
    if (clearTweak) {
      clearTweak.onclick = () => {
        if (clearList(tweakImages)) {
          tweakError = '';
          renderPockets();
          notifyChange();
        }
      };
    }

    if (pivotFiles) {
      pivotFiles.accept = formats.join(',');
      pivotFiles.onchange = () => {
        const files = [...pivotFiles.files];
        pivotFiles.value = '';
        if (files.length) addPocketFiles('pivot', files);
      };
    }
    if (addPivot) {
      addPivot.onclick = () => {
        if (!tweakImages.length && pivotFiles) pivotFiles.click();
      };
    }
    if (clearPivot) {
      clearPivot.onclick = () => {
        if (clearList(pivotImages)) {
          pivotError = '';
          renderPockets();
          notifyChange();
        }
      };
    }

    bindDropZone(tweakPocket, 'tweak');
    bindDropZone(pivotPocket, 'pivot');
    renderPockets();
  }

  return {
    init,
    setPalette,
    palette,
    setProportions,
    proportions,
    reset,
    getPockets,
    ensurePivotUploaded,
    clearPockets,
    syncSource,
    resample,
    sampledPalette: () => (autoPalette ? {...autoPalette} : null)
  };
})();
