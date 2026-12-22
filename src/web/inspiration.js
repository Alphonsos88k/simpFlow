'use strict';

// Stage source images and meshes locally in the browser until Step 3 Render uploads them.
const inspiration = (() => {
  const sample = '/courier.svg';
  const sampleAccent = '#e24936';
  const formats = ['image/png', 'image/jpeg', 'image/webp'];
  const maxBytes = 16 * 1024 * 1024;
  const defaultStatus = 'PNG, JPEG or WebP (up to 16 MB) · or .glb/.gltf/.obj (up to 48 MB) — staged locally until Step 3';

  let canvas, fileInput, clearBtn, prompt, sourceName, sourceError, uploadStatus, onChange;
  let currentURL = sample;
  let pendingFile = null, pendingWidth = 0, pendingHeight = 0;
  let pendingMesh = null;
  let uploadedAsset = null, uploadedForFile = null;
  let uploadedMesh = null, uploadedForMesh = null;
  let revision = 0;

  function clamp(value, min, max) {
    return Math.max(min, Math.min(max, value));
  }

  // Format an RGB pixel for the browser's color input and Blender recipe.
  function hex(r, g, b) {
    return '#' + [r, g, b].map(value => value.toString(16).padStart(2, '0')).join('');
  }

  // ---- Palette sampling -------------------------------------------------------------
  // Extract the subject's dominant colours and map them onto the five recipe slots.
  // Works in CIELAB so "distance" roughly follows what the eye sees (ΔE76).
  const SAMPLE_MAX = 112;
  const MIN_SLOT_DISTANCE = 14;
  const SLOT_ORDER = ['ink', 'cream', 'orange', 'accent', 'leather'];

  function srgbToLinear(value) {
    const c = value / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  }

  function linearToSrgb(value) {
    const c = value <= 0.0031308 ? value * 12.92 : 1.055 * Math.max(0, value) ** (1 / 2.4) - 0.055;
    return Math.round(clamp(c, 0, 1) * 255);
  }

  const labF = t => (t > 216 / 24389 ? Math.cbrt(t) : (24389 / 27 * t + 16) / 116);
  const labInv = t => (t ** 3 > 216 / 24389 ? t ** 3 : (116 * t - 16) / (24389 / 27));

  function rgbToLab(r, g, b) {
    const R = srgbToLinear(r), G = srgbToLinear(g), B = srgbToLinear(b);
    const fx = labF((R * 0.4124564 + G * 0.3575761 + B * 0.1804375) / 0.95047);
    const fy = labF(R * 0.2126729 + G * 0.7151522 + B * 0.0721750);
    const fz = labF((R * 0.0193339 + G * 0.1191920 + B * 0.9503041) / 1.08883);
    return [116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)];
  }

  function labToHex([L, a, b]) {
    const fy = (L + 16) / 116;
    const x = labInv(fy + a / 500) * 0.95047;
    const y = labInv(fy);
    const z = labInv(fy - b / 200) * 1.08883;
    return hex(
      linearToSrgb(3.2404542 * x - 1.5371385 * y - 0.4985314 * z),
      linearToSrgb(-0.9692660 * x + 1.8760108 * y + 0.0415560 * z),
      linearToSrgb(0.0556434 * x - 0.2040259 * y + 1.0572252 * z)
    );
  }

  const deltaE = (p, q) => Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]);
  const chromaOf = lab => Math.hypot(lab[1], lab[2]);
  const hueOf = lab => (Math.atan2(lab[2], lab[1]) * 180 / Math.PI + 360) % 360;

  // Downsample onto a small canvas and convert every pixel to Lab once.
  function readPixels(source) {
    const w0 = source.naturalWidth || source.width || 0;
    const h0 = source.naturalHeight || source.height || 0;
    if (!w0 || !h0) return null;
    const scale = Math.min(1, SAMPLE_MAX / Math.max(w0, h0));
    const w = Math.max(1, Math.round(w0 * scale));
    const h = Math.max(1, Math.round(h0 * scale));
    const thumb = document.createElement('canvas');
    thumb.width = w;
    thumb.height = h;
    const context = thumb.getContext('2d', {willReadFrequently: true});
    context.drawImage(source, 0, 0, w, h);
    const data = context.getImageData(0, 0, w, h).data;
    const n = w * h;
    const labs = new Float32Array(n * 3);
    const alpha = new Uint8Array(n);
    for (let i = 0; i < n; i++) {
      const [L, A, B] = rgbToLab(data[i * 4], data[i * 4 + 1], data[i * 4 + 2]);
      labs[i * 3] = L;
      labs[i * 3 + 1] = A;
      labs[i * 3 + 2] = B;
      alpha[i] = data[i * 4 + 3];
    }
    return {w, h, n, labs, alpha};
  }

  const labAt = (labs, i) => [labs[i * 3], labs[i * 3 + 1], labs[i * 3 + 2]];

  // Summarise the outer ring into a few colours that stand for "background".
  function borderModel({w, h, labs, alpha}) {
    const ring = Math.max(1, Math.round(Math.min(w, h) * 0.03));
    const bins = new Map();
    let total = 0;
    for (let y = 0; y < h; y++) {
      for (let x = 0; x < w; x++) {
        if (x >= ring && x < w - ring && y >= ring && y < h - ring) continue;
        const i = y * w + x;
        if (alpha[i] < 128) continue;
        const [L, A, B] = labAt(labs, i);
        const key = Math.round(L / 9) + ':' + Math.round(A / 12) + ':' + Math.round(B / 12);
        const bin = bins.get(key) || {count: 0, sum: [0, 0, 0]};
        bin.count++;
        bin.sum[0] += L;
        bin.sum[1] += A;
        bin.sum[2] += B;
        bins.set(key, bin);
        total++;
      }
    }
    const model = [];
    let covered = 0;
    for (const bin of [...bins.values()].sort((p, q) => q.count - p.count)) {
      if (model.length >= 10 || (covered / total >= 0.9 && bin.count / total < 0.04)) break;
      model.push(bin.sum.map(value => value / bin.count));
      covered += bin.count;
    }
    return model;
  }

  // Flood-fill from the border through pixels that match the border model.
  function backgroundMask(pixels, model) {
    const {w, h, n, labs, alpha} = pixels;
    const bg = new Uint8Array(n);
    const nearModel = i => model.reduce((best, colour) => Math.min(best, deltaE(labAt(labs, i), colour)), Infinity);
    const queue = [];
    const visit = (i, from) => {
      if (bg[i]) return;
      if (alpha[i] < 128) {
        bg[i] = 1;
        queue.push(i);
        return;
      }
      const d = nearModel(i);
      const smooth = from >= 0 && deltaE(labAt(labs, i), labAt(labs, from)) < 7;
      if (d < 16 || (smooth && d < 30)) {
        bg[i] = 1;
        queue.push(i);
      }
    };
    for (let x = 0; x < w; x++) {
      visit(x, -1);
      visit((h - 1) * w + x, -1);
    }
    for (let y = 0; y < h; y++) {
      visit(y * w, -1);
      visit(y * w + w - 1, -1);
    }
    while (queue.length) {
      const i = queue.pop();
      const x = i % w, y = (i - x) / w;
      if (x > 0) visit(i - 1, i);
      if (x < w - 1) visit(i + 1, i);
      if (y > 0) visit(i - w, i);
      if (y < h - 1) visit(i + w, i);
    }
    return bg;
  }

  // Pick subject pixels: alpha if the image is a cutout, else drop the border-connected background.
  function foregroundIndices(pixels) {
    const {n, alpha} = pixels;
    let transparent = 0;
    for (let i = 0; i < n; i++) if (alpha[i] < 128) transparent++;
    const opaque = [];
    for (let i = 0; i < n; i++) if (alpha[i] >= 128) opaque.push(i);
    if (transparent / n > 0.03) return {indices: opaque, method: 'alpha'};
    const bg = backgroundMask(pixels, borderModel(pixels));
    const subject = opaque.filter(i => !bg[i]);
    // Full-bleed photos (or a subject touching every edge) keep the whole frame.
    if (subject.length < n * 0.06) return {indices: opaque, method: 'full'};
    return {indices: subject, method: 'border'};
  }

  // Seed k-means with the most populated, mutually distinct histogram bins, then run Lloyd.
  function cluster(labs, indices, k = 8) {
    const bins = new Map();
    for (const i of indices) {
      const [L, A, B] = labAt(labs, i);
      const key = Math.round(L / 8) + ':' + Math.round(A / 10) + ':' + Math.round(B / 10);
      const bin = bins.get(key) || {count: 0, sum: [0, 0, 0]};
      bin.count++;
      bin.sum[0] += L;
      bin.sum[1] += A;
      bin.sum[2] += B;
      bins.set(key, bin);
    }
    let centers = [];
    for (const bin of [...bins.values()].sort((p, q) => q.count - p.count)) {
      const mean = bin.sum.map(value => value / bin.count);
      if (centers.every(center => deltaE(center, mean) >= 10)) centers.push(mean);
      if (centers.length >= k) break;
    }
    const assign = new Uint8Array(indices.length);
    let groups = [];
    for (let iter = 0; iter < 12; iter++) {
      const sums = centers.map(() => ({count: 0, sum: [0, 0, 0]}));
      indices.forEach((i, j) => {
        const lab = labAt(labs, i);
        let best = 0, bestD = Infinity;
        centers.forEach((center, c) => {
          const d = deltaE(lab, center);
          if (d < bestD) {
            bestD = d;
            best = c;
          }
        });
        assign[j] = best;
        sums[best].count++;
        sums[best].sum[0] += lab[0];
        sums[best].sum[1] += lab[1];
        sums[best].sum[2] += lab[2];
      });
      groups = sums.filter(group => group.count > 0);
      const next = groups.map(group => group.sum.map(value => value / group.count));
      const moved = next.length !== centers.length || next.some((center, c) => deltaE(center, centers[c]) > 0.5);
      centers = next;
      if (!moved) break;
    }
    // Merge near-duplicates so the strip does not show the same colour twice.
    const merged = [];
    groups.map((group, c) => ({lab: centers[c], count: group.count}))
      .sort((p, q) => q.count - p.count)
      .forEach(item => {
        const twin = merged.find(other => deltaE(other.lab, item.lab) < 8);
        if (!twin) return merged.push({...item});
        const total = twin.count + item.count;
        twin.lab = twin.lab.map((value, axis) => (value * twin.count + item.lab[axis] * item.count) / total);
        twin.count = total;
      });
    return merged.map(item => {
      const share = item.count / indices.length;
      const chroma = chromaOf(item.lab);
      return {lab: item.lab, share, chroma, hue: hueOf(item.lab), weight: share * (1 + chroma / 45)};
    });
  }

  // Warm = reds through yellows in Lab hue (~15°–110°) with visible chroma.
  const warmth = c => (c.chroma >= 12 && c.hue >= 15 && c.hue <= 110 ? 1 : 0);

  function pickBest(candidates, score) {
    let best = null, bestScore = -Infinity;
    for (const candidate of candidates) {
      const value = score(candidate);
      if (value > bestScore) {
        bestScore = value;
        best = candidate;
      }
    }
    return best;
  }

  // Assign clusters to roles; synthesize a role from the others when the image has too few colours.
  function mapRoles(clusters) {
    const substantial = clusters.filter(c => c.share >= 0.03);
    const pool = substantial.length >= 2 ? substantial : clusters;
    const used = new Set();
    const free = () => pool.filter(c => !used.has(c));
    const take = c => {
      if (c) used.add(c);
      return c ? [...c.lab] : null;
    };
    const roles = {};
    // Darkest substantial colour → ink.
    roles.ink = take(pickBest(free(), c => -c.lab[0] + c.share * 10));
    // Lightest colour → cream, but only if it is genuinely light next to ink (else synthesized below).
    const lightEnough = c => c.lab[0] >= 60 || c.lab[0] - (roles.ink?.[0] ?? 0) >= 30;
    roles.cream = take(pickBest(free().filter(lightEnough), c => c.lab[0] - c.chroma * 0.1 + c.share * 10));
    // Most saturated warm colour → orange.
    roles.orange = take(pickBest(free().filter(warmth), c => c.chroma * (0.4 + Math.sqrt(c.share))));
    // Accent and leather may also come from small but real details (≥1%, e.g. a red beak),
    // as long as they are not a near-copy of a colour already chosen.
    const chosen = () => Object.values(roles).filter(Boolean);
    const distinct = c => Math.min(80, ...chosen().map(other => deltaE(other, c.lab)));
    const details = () => clusters.filter(c => c.share >= 0.01 && !used.has(c) && distinct(c) >= 10);
    // Most saturated / most distinctive remaining colour → accent.
    roles.accent = take(pickBest(details(), c => c.chroma * (0.5 + Math.sqrt(c.share)) + distinct(c) * 0.35));
    // Mid-tone secondary → leather.
    roles.leather = take(pickBest(details(), c => Math.sqrt(c.share) * (1 - Math.min(1, Math.abs(c.lab[0] - 45) / 45)) * (1 + c.chroma / 80)));

    // Fill any gaps from what we have so every slot still relates to the image.
    const vivid = pickBest(clusters, c => c.chroma) || {lab: [60, 0, 0]};
    if (!roles.ink) roles.ink = [Math.min(22, (roles.cream || vivid.lab)[0] * 0.3), vivid.lab[1] * 0.3, vivid.lab[2] * 0.3];
    if (!roles.cream) {
      // No real light in the subject: a pale tint of its dominant colour.
      const dominant = pickBest(clusters, c => c.share) || vivid;
      roles.cream = [Math.max(88, Math.min(96, roles.ink[0] + 55)), dominant.lab[1] * 0.15, dominant.lab[2] * 0.15 + 4];
    }
    if (!roles.orange) {
      const warmUsed = pickBest(clusters.filter(warmth), c => c.chroma);
      roles.orange = warmUsed ? [...warmUsed.lab] : [64, 30 + vivid.lab[1] * 0.15, 56];
    }
    if (!roles.accent) roles.accent = [clamp(vivid.lab[0] + 14, 30, 75), vivid.lab[1] * 1.1, vivid.lab[2] * 1.1];
    if (!roles.leather) roles.leather = roles.ink.map((value, axis) => value * 0.5 + roles.orange[axis] * 0.5).map((value, axis) => (axis === 0 ? clamp(value, 28, 50) : value * 0.8));
    return roles;
  }

  // Nudge lightness until every slot is at least MIN_SLOT_DISTANCE away from the earlier slots.
  function separate(roles) {
    const placed = [];
    for (const key of SLOT_ORDER) {
      const lab = [...roles[key]];
      for (let step = 0; step < 12; step++) {
        const clash = pickBest(placed, other => -deltaE(other, lab));
        if (!clash || deltaE(clash, lab) >= MIN_SLOT_DISTANCE) break;
        let dir = lab[0] >= clash[0] ? 1 : -1;
        if (key === 'ink') dir = -1;
        if (key === 'cream') dir = 1;
        if ((dir > 0 && lab[0] > 92) || (dir < 0 && lab[0] < 8)) dir = -dir;
        lab[0] = clamp(lab[0] + dir * 6, 4, 97);
        if (step >= 6) {
          // Lightness alone was not enough: push chroma away as well.
          lab[1] += (lab[1] - clash[1] || 1) * 0.3;
          lab[2] += (lab[2] - clash[2] || 1) * 0.3;
        }
      }
      roles[key] = lab;
      placed.push(lab);
    }
    return roles;
  }

  // Public: sample an <img>, <canvas> or ImageBitmap. Returns null if nothing usable is visible.
  function samplePalette(source) {
    try {
      const pixels = readPixels(source);
      if (!pixels) return null;
      const {indices, method} = foregroundIndices(pixels);
      if (!indices.length) return null;
      const clusters = cluster(pixels.labs, indices);
      if (!clusters.length) return null;
      const roles = separate(mapRoles(clusters));
      const colors = Object.fromEntries(Object.entries(roles).map(([key, lab]) => [key, labToHex(lab)]));
      const swatches = [...clusters]
        .sort((p, q) => q.weight - p.weight)
        .slice(0, 6)
        .map(c => ({hex: labToHex(c.lab), share: Math.round(c.share * 1000) / 1000}));
      return {colors, swatches, method, foreground: Math.round(indices.length / pixels.n * 1000) / 1000};
    } catch {
      return null;
    }
  }

  // Tell Creative Direction which source is active before the app-wide change notifier runs.
  function announceSource(detail) {
    window.dispatchEvent(new CustomEvent('simpflow:source', {detail}));
  }

  // Report recoverable errors beside the image without replacing the last valid source.
  function report(message = '') {
    if (!sourceError) return;
    sourceError.textContent = message;
    sourceError.hidden = !message;
  }

  // A null accent identifies a non-color change and preserves the user's chosen color.
  function notify(accent, extra = {}) {
    if (onChange) {
      onChange({accent, name: sourceName ? sourceName.textContent : 'courier.svg', prompt: prompt ? prompt.value : '', ...extra});
    }
  }

  function setStatus(message) {
    if (uploadStatus) uploadStatus.textContent = message || defaultStatus;
  }

  function hasPendingSource() {
    return Boolean(pendingFile || pendingMesh || uploadedAsset || uploadedMesh);
  }

  function syncClearButton() {
    if (clearBtn) clearBtn.hidden = !hasPendingSource();
  }

  function readDataUrl(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ''));
      reader.onerror = () => reject(new Error('Could not read the selected file.'));
      reader.readAsDataURL(file);
    });
  }

  // Validate a user-selected image file before creating object URLs.
  function validateImage(file) {
    if (!formats.includes(file.type)) return 'Choose a PNG, JPEG or WebP image.';
    if (file.size > maxBytes) return 'Choose an image up to 16 MB.';
    return '';
  }

  // Commit only the latest decoded image, keeping files strictly local until Step 3 Render.
  async function load(file, announce) {
    const request = ++revision;
    report();
    if (file) {
      const problem = validateImage(file);
      if (problem) return report(problem);
    }
    const url = file ? URL.createObjectURL(file) : sample;
    const image = new Image();
    image.src = url;
    let accent, sampled = null;
    try {
      await image.decode();
      if (request !== revision) {
        if (file) URL.revokeObjectURL(url);
        return;
      }
      sampled = file ? samplePalette(image) : null;
      accent = sampled?.colors.accent || sampleAccent;
      if (canvas) {
        const scale = Math.min(1, 1280 / Math.max(image.naturalWidth, image.naturalHeight));
        // The example SVG has a viewBox but no explicit raster dimensions.
        canvas.width = file ? Math.max(1, Math.round(image.naturalWidth * scale)) : 640;
        canvas.height = file ? Math.max(1, Math.round(image.naturalHeight * scale)) : 820;
        canvas.getContext('2d').drawImage(image, 0, 0, canvas.width, canvas.height);
      }
    } catch {
      if (file) URL.revokeObjectURL(url);
      if (request === revision) report(file ? 'Cannot read this image. Try another file.' : 'Courier sample unavailable.');
      return;
    }
    if (currentURL !== sample) URL.revokeObjectURL(currentURL);
    currentURL = url;
    if (sourceName) sourceName.textContent = file ? file.name : 'courier.svg';

    if (!file) {
      clearUpload();
      announceSource({sourceMode: 'courier', image: null, url: '', name: 'courier.svg', palette: null, willNotify: Boolean(announce)});
      if (announce) notify(accent, {sourceMode: 'courier', upload: null});
      return;
    }

    pendingFile = file;
    pendingWidth = image.naturalWidth;
    pendingHeight = image.naturalHeight;
    pendingMesh = null;
    uploadedAsset = null;
    uploadedForFile = null;
    uploadedMesh = null;
    uploadedForMesh = null;
    setStatus('Image staged locally: ' + file.name + ' (uploads on Step 3 Render)');
    syncClearButton();
    announceSource({sourceMode: 'image_sculpt', image, url, name: file.name, palette: sampled, willNotify: Boolean(announce)});
    if (announce) notify(accent, {sourceMode: 'image_sculpt', upload: null});
  }

  // Stage a mesh locally without uploading until Step 3 Render calls ensureMeshUploaded().
  function setPendingMesh(file) {
    if (!file) {
      pendingMesh = null;
      uploadedMesh = null;
      uploadedForMesh = null;
      syncClearButton();
      return;
    }
    ++revision;
    report();
    pendingFile = null;
    pendingWidth = 0;
    pendingHeight = 0;
    uploadedAsset = null;
    uploadedForFile = null;
    pendingMesh = file;
    uploadedMesh = null;
    uploadedForMesh = null;
    setSourceLabel(file.name);
    setStatus('Mesh staged locally: ' + file.name + ' (uploads on Step 3 Render)');
    syncClearButton();
    announceSource({sourceMode: 'mesh_import', image: null, url: '', name: file.name, palette: null, willNotify: true});
    notify(null, {sourceMode: 'mesh_import'});
  }

  // Upload the staged source image once during Step 3 Render and cache its descriptor.
  async function ensureUploaded() {
    if (!pendingFile) return uploadedAsset ? {...uploadedAsset} : null;
    if (uploadedAsset && uploadedForFile === pendingFile) return {...uploadedAsset};

    const file = pendingFile;
    const dataUrl = await readDataUrl(file);
    const response = await fetch('/api/upload', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({filename: file.name, dataUrl})
    });
    const data = await response.json().catch(() => null);
    if (!response.ok || !data || !(data.assetId || data.id)) {
      throw new Error(data?.error || 'Could not upload image for 3D sculpting.');
    }
    const asset = {
      assetId: data.assetId || data.id,
      filename: data.filename || file.name,
      width: data.width || pendingWidth,
      height: data.height || pendingHeight,
      url: data.url || '',
      kind: 'image'
    };
    if (pendingFile === file) {
      uploadedAsset = asset;
      uploadedForFile = file;
      setStatus('Uploaded image: ' + asset.filename);
      syncClearButton();
    }
    return {...asset};
  }

  // Upload the staged mesh once during Step 3 Render and cache its descriptor.
  async function ensureMeshUploaded() {
    if (!pendingMesh) return uploadedMesh ? {...uploadedMesh} : null;
    if (uploadedMesh && uploadedForMesh === pendingMesh) return {...uploadedMesh};

    const file = pendingMesh;
    const dataUrl = await readDataUrl(file);
    const response = await fetch('/api/upload-mesh', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({filename: file.name, dataBase64: dataUrl})
    });
    const data = await response.json().catch(() => null);
    if (!response.ok || !data || !(data.assetId || data.id)) {
      throw new Error(data?.error || 'Could not upload mesh for preview.');
    }
    const mesh = {
      ...data,
      assetId: data.assetId || data.id,
      filename: data.filename || file.name,
      url: data.url || '',
      kind: 'mesh'
    };
    if (pendingMesh === file) {
      uploadedMesh = mesh;
      uploadedForMesh = file;
      setStatus('Uploaded mesh: ' + mesh.filename);
      syncClearButton();
    }
    return {...mesh};
  }

  // Convert displayed coordinates to clamped pixel indices in the scaled preview.
  function pick(event) {
    if (!canvas) return;
    const bounds = canvas.getBoundingClientRect();
    if (!canvas.width || !canvas.height || !bounds.width || !bounds.height) return;
    const x = clamp(Math.floor((event.clientX - bounds.left) * canvas.width / bounds.width), 0, canvas.width - 1);
    const y = clamp(Math.floor((event.clientY - bounds.top) * canvas.height / bounds.height), 0, canvas.height - 1);
    const [r, g, b, alpha] = canvas.getContext('2d').getImageData(x, y, 1, 1).data;
    if (!alpha) return report('Choose a visible part of the illustration.');
    report();
    notify(hex(r, g, b));
  }

  function clearUpload() {
    pendingFile = null;
    pendingWidth = 0;
    pendingHeight = 0;
    pendingMesh = null;
    uploadedAsset = null;
    uploadedForFile = null;
    uploadedMesh = null;
    uploadedForMesh = null;
    syncClearButton();
    setStatus(defaultStatus);
  }

  function setUpload(asset) {
    pendingFile = null;
    pendingWidth = 0;
    pendingHeight = 0;
    pendingMesh = null;
    uploadedForFile = null;
    uploadedMesh = null;
    uploadedForMesh = null;
    uploadedAsset = asset ? {...asset} : null;
    syncClearButton();
    if (uploadedAsset) setStatus('Uploaded: ' + uploadedAsset.filename);
    else setStatus(defaultStatus);
  }

  function getUpload() {
    return uploadedAsset ? {...uploadedAsset} : null;
  }

  function setSourceLabel(label) {
    if (sourceName) sourceName.textContent = label || 'courier.svg';
  }

  // Restore the example illustration and its accent, revoking any staged ObjectURL.
  function reset() {
    if (fileInput) fileInput.value = '';
    clearUpload();
    return load(null, true);
  }

  // Bind once at app startup. Navigating between steps preserves the current staged source.
  function init(callback) {
    onChange = callback;
    canvas = document.getElementById('sourceCanvas');
    fileInput = document.getElementById('sourceFile');
    clearBtn = document.getElementById('clearSource');
    sourceName = document.getElementById('sourceName');
    sourceError = document.getElementById('sourceError');
    uploadStatus = document.getElementById('uploadStatus');
    prompt = document.getElementById('prompt');

    if (fileInput) {
      fileInput.accept = formats.join(',');
      fileInput.onchange = () => {
        const file = fileInput.files[0];
        fileInput.value = '';
        if (file) load(file, true);
      };
    }

    const useSample = document.getElementById('useSample');
    if (useSample) useSample.onclick = reset;
    if (clearBtn) {
      clearBtn.onclick = reset;
      clearBtn.hidden = true;
    }
    if (prompt) prompt.oninput = () => notify(null);
    if (canvas) canvas.onclick = pick;

    setStatus(defaultStatus);
    return load(null, false);
  }

  // The current object URL remains valid until another image replaces it.
  function previewURL() {
    return currentURL;
  }

  function getInfluences() {
    return [];
  }

  return {
    init,
    reset,
    previewURL,
    getInfluences,
    getUpload,
    setUpload,
    clearUpload,
    setSourceLabel,
    setPendingMesh,
    ensureUploaded,
    ensureMeshUploaded,
    hasPendingSource,
    samplePalette
  };
})();
