'use strict';
// Plain-English ? tips for every setting. Owner: Clover.
// Markers are injected at runtime by element id, so markup can move freely: a debounced
// MutationObserver re-scans and adds any missing ? without ever doubling one up.
// Ranges and defaults come from lib/runtime.py (_RENDER_FLOATS/_INTS, RUNTIME_DEFAULTS,
// validate_runtime), the inputs' min/max/step, app.js QUALITY_PRESETS and src/blender/*.
(() => {
  // t: what it does, in plain English. m: range · step · default, shown as a mono footer line.
  const DETAIL = {
    t: 'How finely the model is built and textured. Low bakes 1K (1024 px) textures with a 10k–25k triangle budget, Medium 2K with 30k–80k, High 4K with 80k–200k. Higher looks crisper up close but bakes slower.',
    m: 'Low · Medium · High — default Medium'
  };
  const STYLE = {
    t: 'The look preset: lighting, materials and shading in one pick. Step 1 and Step 3 share it, so changing one changes the other. Custom lets you describe your own look in words.',
    m: 'Preset list · default Parcel post (set in Settings › General)'
  };
  const ENGINE = 'Cycles traces light for the most accurate result. The GPU options need an NVIDIA card (OptiX for RTX, CUDA for older cards) and quietly fall back to CPU if none is found. EEVEE is real-time and much faster, good for drafts.';
  const YAW = 'Turns the camera around the character, in degrees. 0° is the front, 90° the right side, −90° the left, ±180° the back.';
  const SWATCH = part => ({t: `Color of the ${part}. With an uploaded inspiration image, Step 2 auto-samples a matching palette from your picture. Pick a color or type a 6-digit hex code to override it; the preview updates live.`, m: '#rrggbb hex · auto-sampled from uploaded images'});

  const TIPS = {
    // Header
    projectName: {label: 'Project name', t: 'Names this project in the header, recipes and run folders. Enter saves it; Esc puts the old name back.', m: 'Text · 1–64 characters · default Courier'},

    // Step 1 · Inspiration
    sampleColorHex: {t: 'Accent color for your palette (and the courier cap and satchel flap when enabled). Step 2 auto-samples colors from uploaded inspiration images; click the reference image or type a hex code to override.', m: '#rrggbb hex · default #e24936'},
    prompt: {t: 'Free-text notes on what should change. They are saved into the render recipe for this run.', m: 'Text · 0–1000 characters · optional'},
    inspirationStyle: STYLE,
    inspirationDetail: DETAIL,
    customStylePrompt: {t: 'Describe the look in words: lighting, material and mood. Preview style turns it into shader settings, helped by your local Ollama model when one is set.', m: 'Text · 0–600 characters'},
    customStyleName: {label: 'Preset name', t: 'Saves the custom look above as a reusable style preset under this name.', m: 'Text · up to 64 characters'},
    isolateMount: {label: 'Subject isolation', t: 'Automatically separates your main subject from the background using GrabCut. Drag a Box (B) around the subject, paint Keep (K) to add areas back, or paint Remove (R) to erase background. Press V to flip between Original and Cutout. Marks stay on this computer and feed Step 3 image sculpts.', m: 'Shortcuts: B box · K keep · R remove · V original/cutout'},
    isoSize: {label: 'Brush size', t: 'Size of the Keep and Remove mask brush as a share of the image width. Use smaller brushes for tight edges and larger ones for wide background patches.', m: '0.5%–25% of image width · shortcuts [ and ] · default 3%'},
    isoAuto: {label: 'Auto-apply cutout', t: 'Re-runs the cutout right after each brush stroke or box drag so you see the result immediately. Turn it off if you want to paint several marks before applying.', m: 'On / Off · default On'},

    // Step 2 · Creative direction
    swatch_ink: SWATCH('dark primary tones (courier body and wings)'),
    swatch_cream: SWATCH('light fill tones (courier face and belly)'),
    swatch_orange: SWATCH('warm highlight tones (courier beak and feet)'),
    swatch_accent: SWATCH('accent tones (courier cap and satchel flap)'),
    swatch_leather: SWATCH('secondary midtones (courier satchel and strap)'),
    widthScale: {t: 'Stretches the character sideways. 1.00× is the original; 0.75× is a quarter slimmer, 1.35× is about a third wider.', m: '0.75–1.35× · step 0.05 · default 1.00×'},
    heightScale: {t: 'Stretches the character up or down. 1.00× is the original; 0.75× is a quarter shorter, 1.35× about a third taller.', m: '0.75–1.35× · step 0.05 · default 1.00×'},
    tweakPocket: {label: 'Style Tweak', t: 'Reference images that nudge the look while keeping the subject. Each one gets its own strength slider. You can use this pocket or Pivot Folder, never both.', m: '0–8 images · PNG/JPEG/WebP · up to 16 MB each'},
    pivotPocket: {label: 'Pivot Folder', t: 'Reference images that replace the subject outright. With an image-based 3D source, the first pivot image becomes the picture that gets sculpted. Use this pocket or Style Tweak, never both.', m: '0–8 images · each at full weight (100%)'},
    tweakWeight: {label: 'Tweak strength', t: 'How strongly this image steers the look. 0% ignores it, 100% pulls hardest. It is saved to the recipe as an influence weight.', m: '0–100% · step 5 · default 50%'},
    directionNotes: {t: 'Notes saved to recipe.json with this direction, for the next render or a teammate.', m: 'Text · 0–1000 characters · optional'},

    // Step 3 · Blender studio: Source & Style
    sourceMode: {t: 'What Blender builds. Courier demo uses the bundled character. Image → 3D Sculpt sculpts your Step 1 image on this computer. Imported mesh renders your .glb/.gltf/.obj. Local 3D AI endpoint sends the image to the URL in Settings › 3D Models.', m: '4 sources · default Built-in Courier demo'},
    style: STYLE,
    detail: DETAIL,

    // Output & Clarity
    resPreset: {t: 'Picks a common output size and fills in Width and Height. It switches to Custom when you type your own numbers.', m: '512² to 4096² · default 864 × 864'},
    resX: {t: 'Output width in pixels. Bigger is sharper but slower: doubling both sides is roughly four times the work.', m: '256–4096 px · step 1 · default 864'},
    resY: {t: 'Output height in pixels. Bigger is sharper but slower: doubling both sides is roughly four times the work.', m: '256–4096 px · step 1 · default 864'},
    qualityPreset: {t: 'Sets Samples, Max Bounces, Adaptive Noise and Crispness in one go. Draft 10 / 4 / 0.05 / 0, Balanced 32 / 6 / 0.02 / 0.1, High 64 / 8 / 0.01 / 0.2, Ultra 128 / 12 / 0.005 / 0.25. Fine-tune them afterwards if you like.', m: 'Draft · Balanced · High · Ultra — default Balanced'},
    engine: {t: ENGINE, m: '4 engines · default Cycles · CPU (Settings › Default engine)'},
    outputFormat: {t: 'File type saved. PNG is 8-bit and lossless; PNG16 keeps 16-bit color for editing; WEBP is smaller; JPEG is smallest (quality 94), has no transparency and is flattened onto the dark studio background.', m: 'PNG · PNG16 · WEBP · JPEG — default PNG'},
    samples: {t: 'Light samples per pixel. More means less grain, and render time grows about in step. 32–64 is plenty for previews; use 128 or more for finals. EEVEE only uses 4–64.', m: '1–512 samples/px · step 1 · default 32'},
    maxBounces: {t: 'How many times light may bounce off surfaces. More gives richer, brighter indirect light but slows Cycles down. 4–8 suits most scenes. EEVEE ignores it.', m: '1–16 bounces · step 1 · default 6'},
    denoise: {t: 'Cleans leftover grain with Intel Open Image Denoise once the render finishes. Keep it on with low samples; turn it off to see the raw render. Cycles only.', m: 'On / Off · default On'},
    adaptiveThreshold: {t: 'Noise level at which Cycles stops working on a pixel. Lower is cleaner but slower; higher is faster but grainier. 0.01–0.02 suits most renders.', m: '0.001–0.1 · step 0.001 · default 0.02'},
    sharpen: {t: 'Sharpening applied after the render. 0 is none and 1 is the strongest. Small values (0.1–0.25) add bite; high values can outline edges.', m: '0–1 · step 0.05 · default 0.1'},
    colorLook: {t: 'Contrast curve for the final image. None keeps tones neutral; each step up adds more contrast and punch. The Flat 2D style ignores it.', m: '6 levels · default None'},
    exposure: {t: 'Overall brightness in photographic stops (EV). +1 doubles the light, −1 halves it, 0 keeps the scene as lit.', m: '−3 to +3 EV · step 0.05 · default 0'},

    // Camera & Lens
    angle: {t: YAW + ' The slider and the Left / Front / Right / Back buttons set the same value.', m: '−180° to 180° · step 1° · default 17° (Settings › General)'},
    elevation: {t: 'Camera height as an angle. 0° is eye level, positive looks down from above, negative looks up from below.', m: '−20° to 45° · step 1° · default 9°'},
    cameraScale: {t: 'Orthographic: how much of the scene fits across the frame, in metres (Blender units). Perspective: how far back the camera sits. Either way, bigger shows more of the scene and makes the character smaller.', m: '2.5–8.5 · step 0.05 · default 5.05'},
    cameraType: {t: 'Orthographic is flat with no perspective, like a technical drawing. Perspective behaves like a real lens and unlocks Focal Length and Depth of Field.', m: 'Orthographic · Perspective — default Orthographic'},
    focalLength: {t: 'Lens length in millimetres on a 36 mm sensor. Low is wide-angle with more distortion; high is telephoto and flatter. The camera backs off automatically to keep the framing. 50 mm looks natural.', m: '24–135 mm · step 1 · default 50 · Perspective only'},
    dofEnabled: {t: 'Blurs what is in front of and behind the character, with focus locked on the character. Aperture sets how strong the blur is.', m: 'On / Off · default Off · Perspective only'},
    dofFstop: {t: 'Aperture in f-stops. Lower means shallower focus and a blurrier background (f/1.4 is strongest); higher keeps more in focus (f/16 is almost none).', m: 'f/1.4–f/16 · step 0.1 · default 4.0 · needs Depth of Field'},

    // Lighting & Stage
    lightIntensity: {t: 'Multiplies the brightness of every studio light (key, fill and rim). 1 is the style’s normal level; 2 is twice as bright, 0.5 half.', m: '0.25–2.5× · step 0.05 · default 1.0'},
    rimIntensity: {t: 'Extra multiplier on the rim light only, the back light that outlines the silhouette. 0 turns it off, 1 is normal, 3 is triple. It stacks with Key Intensity.', m: '0–3× · step 0.05 · default 1.0'},
    lightYaw: {t: 'Swings the whole light rig around the character, in degrees. 0° is the style’s own setup; ±180° moves the key light round to the back.', m: '−180° to 180° · step 5° · default 0°'},
    backgroundMode: {label: 'Background', t: 'Chooses what appears behind the subject while keeping natural global-illumination lighting. Studio arch uses the style’s curved backdrop; Solid color fills one color; Studio gradient blends bottom to top; Custom image places your uploaded photo behind the subject; Transparent outputs alpha with no backdrop.', m: '5 modes · default Studio arch'},
    bgColor: {label: 'Background color', t: 'Fill color when Background is Solid color, or the lower horizon color when Background is Studio gradient.', m: '#rrggbb hex · default #1b2030'},
    bgColorTop: {label: 'Top color', t: 'Upper zenith color blended from Bottom color when Background is Studio gradient.', m: '#rrggbb hex · default #0f1320 · Gradient only'},
    bgImageRow: {label: 'Backdrop image', t: 'Upload a local PNG, JPEG or WebP photo to sit behind the subject. It cover-fits the frame and packs directly into scene.blend so renders stay self-contained.', m: 'PNG/JPEG/WebP · up to 16 MB · local only'},
    transparentBg: {t: 'Renders with a see-through background (alpha). Syncs with Background: switching this on selects Transparent, and turning it off returns to Studio arch. Use PNG or WEBP because JPEG cannot store transparency.', m: 'On / Off · default Off'},
    showBackdrop: {t: 'Shows the curved studio wall behind the character. Only active when Background is set to Studio arch.', m: 'On / Off · default On · Studio arch only'},
    showPlinth: {t: 'Shows the pedestal the character stands on.', m: 'On / Off · default On'},

    // Creative direction › Accessories & Step 3 Pose
    equipped: {t: 'Optional Courier cap in Creative direction › Accessories, placed at the spot chosen in Attach to. It starts off for uploaded images and imported meshes, and uses your Settings default for the built-in Courier demo.', m: 'On / Off · off by default for uploads & meshes'},
    capSocket: {t: 'Where the optional Courier cap attaches when switched on. head_top wears it normally; neck hangs it at 54% size; hand_L and hand_R hold it at 62% size.', m: 'head_top · neck · hand_L · hand_R — default head_top'},
    pose: {t: 'Body pose at render time. neutral is the rest stance, cheer raises both flippers, action leans into a stride with flippers swinging.', m: 'neutral · cheer · action — default neutral'},

    // Settings › General
    defaultProjectName: {t: 'Project name used for new runs and shown in the header.', m: 'Text · 1–64 characters · default Courier'},
    theme: {t: 'Color theme for the app: Tokyo Night (cool blues) or Monokai (warm greens). It previews at once; Cancel restores the saved one.', m: 'Tokyo Night · Monokai — default Tokyo Night'},
    defaultAngle: {t: 'Camera yaw the studio starts with. ' + YAW, m: '−180° to 180° · step 1° · default 17°'},
    defaultHat: {t: 'Whether the optional Courier cap starts on for the built-in Courier demo. Uploaded images and imported meshes always start with the cap off.', m: 'On / Off · default On for Courier demo'},
    defaultDetail: {t: 'Detail tier preselected in Steps 1 and 3. Low bakes 1K textures, Medium 2K, High 4K.', m: 'Low · Medium · High — default Medium'},
    defaultStyle: {t: 'Style preset preselected for new renders.', m: 'Preset list · default Parcel post'},
    defaultEngine: {t: 'Renderer preselected for new renders. ' + ENGINE, m: '4 engines · default Cycles · CPU'},
    showSplashOnLaunch: {t: 'Opens the Studio Setup checklist the next time simpFlow starts. Closing or skipping that checklist switches this back off.', m: 'On / Off · off once setup is dismissed'},

    // Settings › Blender
    blenderSelect: {label: 'Blender installation', t: 'Pick one of the Blender installs found on this computer; it fills in the path below.', m: 'Detected installs · newest first'},
    blenderPath: {t: 'Full path to blender.exe. Leave blank to auto-detect. A BLENDER_PATH environment variable overrides this until it is unset.', m: 'File path · blank = auto-detect'},

    // Settings › Blender MCP
    mcpCommand: {t: 'Optional program that starts an external MCP server, such as uvx or blender-mcp: a full path or a name on PATH. simpFlow talks to its bundled add-on directly, so you can leave this blank.', m: 'Command · optional · default blank'},
    mcpArgs: {t: 'Arguments passed to the MCP server command above, separated by spaces.', m: 'Text · optional · default blank'},
    mcpHost: {t: 'Address the Blender add-on listens on. Keep 127.0.0.1 (this computer) unless Blender runs elsewhere. Letters, digits, dots, colons, brackets and dashes only.', m: 'Host · default 127.0.0.1'},
    mcpPort: {t: 'Network port of the add-on socket. It must match the port set inside Blender’s add-on.', m: '1–65535 · default 9876'},

    // Settings › 3D Models
    reconstructMode: {t: 'How an uploaded image becomes 3D. Procedural sculpt runs on this computer’s CPU. Local 3D AI endpoint sends it to your own model server (URL below). Built-in Courier ignores the image and uses the template.', m: '3 modes · default Procedural image sculpt'},
    reconstructEndpoint: {t: 'URL of your local 3D model server. It receives the image and sends back a .glb/.obj mesh. Must start with http:// or https://.', m: 'URL · optional · e.g. http://127.0.0.1:8001/reconstruct'},
    ollamaModel: {t: 'Name of a local Ollama model that helps turn custom style descriptions into shader settings. Leave blank to skip it.', m: 'Model name · up to 128 characters · optional'},

    // Setup splash
    setupBlenderSelect: {label: 'Blender version', t: 'Which installed Blender simpFlow uses, the same choice as Settings › Blender. Ignored while BLENDER_PATH is set.', m: 'Detected installs'}
  };

  // Controls without an id, or whose ? belongs on a nearby title instead of a label.
  const SELECTORS = [{sel: '.tweakCard input[type=range]', key: 'tweakWeight', anchor: el => el.closest('.pocketCard')?.querySelector('.pocketName')}];
  const ANCHORS = {
    isolateMount: el => el.querySelector('#isoTitle'),
    bgImageRow: el => el.querySelector('#bgImageLabel'),
    tweakPocket: el => el.querySelector('.pocketTitle'),
    pivotPocket: el => el.querySelector('.pocketTitle')
  };
  const FORM = 'input, select, textarea, .unitInput';

  const bound = new Map(); // control → ? marker
  let descs, bubble, current = null, pinned = false, showTimer = 0, hideTimer = 0, scanTimer = 0;
  const supportsPopover = typeof HTMLElement !== 'undefined' && 'popover' in HTMLElement.prototype;

  const make = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  };
  const clean = text => String(text || '').replace(/\s+/g, ' ').trim();
  const addToken = (el, attr, token) => {
    const list = (el.getAttribute(attr) || '').split(/\s+/).filter(Boolean);
    if (!list.includes(token)) el.setAttribute(attr, [...list, token].join(' '));
  };

  // ---- Shared hidden descriptions for aria-describedby --------------------------------
  function descId(key) {
    const id = 'help-desc-' + key;
    if (!document.getElementById(id)) {
      const tip = TIPS[key];
      const span = make('span', null, clean(tip.t + ' ' + tip.m));
      span.id = id;
      descs.append(span);
    }
    return id;
  }

  // Wrap a label's leading text in one span so the ? sits right beside it in any layout.
  function textHost(control, label) {
    const done = [...label.children].find(child => child.classList.contains('helpLabel'));
    if (done) return done.firstElementChild;
    if (!label.contains(control)) {
      const span = make('span', 'helpText');
      span.append(...label.childNodes);
      label.append(span);
      return span;
    }
    const first = label.firstElementChild;
    if (label.classList.contains('field') && first && first.tagName === 'SPAN' && !first.contains(control) && !first.matches(FORM)) return first;
    const lead = [];
    for (const node of label.childNodes) {
      if (node.nodeType === 1 && (node.matches(FORM) || node.querySelector(FORM))) break;
      lead.push(node);
    }
    if (!lead.some(node => clean(node.textContent))) return null;
    const span = make('span', 'helpText');
    label.insertBefore(span, lead[0]);
    span.append(...lead);
    return span;
  }

  function marker(key, name) {
    const q = make('span', 'helpQ', '?');
    q.setAttribute('role', 'button');
    q.tabIndex = 0;
    q.dataset.help = key;
    q.setAttribute('aria-label', 'What is ' + name + '?');
    q.setAttribute('aria-describedby', descId(key));
    return q;
  }

  function inject(control, key, customAnchor) {
    const tip = TIPS[key];
    if (!tip) return;
    const old = bound.get(control);
    if (old && old.isConnected) return;
    const label = customAnchor ? null : control.labels?.[0] || null;
    let host = customAnchor || (label && textHost(control, label));
    const name = clean(tip.label || host?.textContent || control.getAttribute('aria-label') || key);
    const q = marker(key, name);

    if (host) {
      if (host.parentElement?.classList.contains('helpLabel')) {
        const existing = host.parentElement.querySelector('.helpQ');
        if (existing) { bound.set(control, existing); return; }
        host.parentElement.append(q);
      } else {
        const wrap = make('span', 'helpLabel');
        host.before(wrap);
        wrap.append(host, q);
      }
      // A label holding the ? would add "What is …?" to the control's name, so point the name at the text only.
      if (label && (control.dataset.helpNamed || (!control.hasAttribute('aria-label') && !control.hasAttribute('aria-labelledby')))) {
        if (!host.id) host.id = 'help-lbl-' + (control.id || key);
        control.setAttribute('aria-labelledby', host.id);
        control.dataset.helpNamed = '1';
      }
    } else {
      q.classList.add('helpQ-after');
      control.after(q);
    }
    if (control.matches(FORM)) addToken(control, 'aria-describedby', descId(key));
    bound.set(control, q);
  }

  function scan() {
    for (const key of Object.keys(TIPS)) {
      const control = document.getElementById(key);
      if (!control) continue;
      const anchor = ANCHORS[key];
      if (anchor) {
        const host = anchor(control);
        if (host) inject(control, key, host);
      } else {
        inject(control, key, null);
      }
    }
    for (const {sel, key, anchor} of SELECTORS) {
      for (const control of document.querySelectorAll(sel)) {
        const host = anchor(control);
        if (host) inject(control, key, host);
      }
    }
    for (const [control, q] of bound) if (!control.isConnected && !q.isConnected) bound.delete(control);
    if (current && !current.isConnected) hide();
  }

  // ---- One fixed bubble, lifted into the top layer so no overflow or modal can hide it ----
  function buildBubble() {
    bubble = make('div', 'helpBubble');
    bubble.id = 'helpBubble';
    bubble.setAttribute('role', 'tooltip');
    if (supportsPopover) bubble.setAttribute('popover', 'manual');
    else bubble.hidden = true;
    bubble.append(make('p', 'helpBubbleTitle'), make('p', 'helpBubbleText'), make('p', 'helpBubbleMeta'), make('i', 'helpCaret'));
    bubble.addEventListener('pointerenter', () => clearTimeout(hideTimer));
    bubble.addEventListener('pointerleave', event => { if (event.pointerType === 'mouse' && !pinned) hideSoon(); });
    document.body.append(bubble);
  }

  const isOpen = () => supportsPopover ? bubble.matches(':popover-open') : !bubble.hidden;

  function place() {
    if (!current) return;
    const r = current.getBoundingClientRect();
    const vw = document.documentElement.clientWidth, vh = document.documentElement.clientHeight;
    const w = bubble.offsetWidth, h = bubble.offsetHeight, gap = 9, edge = 8;
    let side = 'top', top = r.top - h - gap;
    if (top < edge) { side = 'bottom'; top = r.bottom + gap; }
    if (top + h > vh - edge) top = Math.max(edge, vh - h - edge);
    const left = Math.max(edge, Math.min(r.left + r.width / 2 - w / 2, vw - w - edge));
    bubble.style.left = Math.round(left) + 'px';
    bubble.style.top = Math.round(top) + 'px';
    bubble.dataset.side = side;
    bubble.style.setProperty('--caret', Math.round(Math.max(12, Math.min(r.left + r.width / 2 - left, w - 12))) + 'px');
  }

  function show(q) {
    clearTimeout(hideTimer);
    clearTimeout(showTimer);
    const tip = TIPS[q.dataset.help];
    if (!tip) return;
    const [title, text, meta] = bubble.children;
    title.textContent = q.getAttribute('aria-label').replace(/^What is (.*)\?$/, '$1');
    text.textContent = tip.t;
    meta.textContent = tip.m;
    current?.removeAttribute('data-open');
    current = q;
    q.dataset.open = '';
    // A popover shown after a modal dialog stacks above it; inside the dialog it also stays interactive.
    const home = q.closest('dialog[open]') || document.body;
    if (supportsPopover && isOpen()) bubble.hidePopover();
    if (bubble.parentElement !== home) home.append(bubble);
    if (supportsPopover) bubble.showPopover();
    else bubble.hidden = false;
    place();
  }

  function hide() {
    clearTimeout(showTimer);
    clearTimeout(hideTimer);
    pinned = false;
    current?.removeAttribute('data-open');
    current = null;
    if (!bubble || !isOpen()) return;
    if (supportsPopover) bubble.hidePopover();
    else bubble.hidden = true;
  }

  function hideSoon() {
    clearTimeout(hideTimer);
    hideTimer = setTimeout(hide, 140);
  }

  // Click, tap, Enter or Space pin the tip open; doing it again closes it.
  function toggle(q) {
    if (pinned && current === q) { hide(); return; }
    show(q);
    pinned = true;
  }

  function wire() {
    document.addEventListener('pointerover', event => {
      const q = event.target.closest?.('.helpQ');
      if (!q || event.pointerType !== 'mouse' || q.contains(event.relatedTarget)) return;
      if (pinned && current !== q) pinned = false;
      clearTimeout(showTimer);
      showTimer = setTimeout(() => show(q), current ? 0 : 90);
    });
    document.addEventListener('pointerout', event => {
      const q = event.target.closest?.('.helpQ');
      if (!q || event.pointerType !== 'mouse' || q.contains(event.relatedTarget)) return;
      clearTimeout(showTimer);
      if (!pinned) hideSoon();
    });
    document.addEventListener('focusin', event => {
      if (event.target.classList?.contains('helpQ')) show(event.target);
    });
    document.addEventListener('focusout', event => {
      if (event.target.classList?.contains('helpQ') && event.target === current) hideSoon();
    });
    // Capture phase: stop the label from toggling its switch or focusing its input.
    document.addEventListener('click', event => {
      const q = event.target.closest?.('.helpQ');
      if (!q) return;
      event.preventDefault();
      event.stopPropagation();
      toggle(q);
    }, true);
    document.addEventListener('pointerdown', event => {
      if (!current || event.target.closest?.('.helpQ') || bubble.contains(event.target)) return;
      hide();
    }, true);
    // Esc closes the tip first, without also closing the Settings dialog behind it.
    window.addEventListener('keydown', event => {
      if (event.key === 'Escape' && current && isOpen()) {
        event.preventDefault();
        event.stopPropagation();
        const q = current;
        hide();
        if (document.activeElement !== q && q.isConnected) q.focus({preventScroll: true});
        return;
      }
      const q = event.target.classList?.contains('helpQ') ? event.target : null;
      if (q && (event.key === 'Enter' || event.key === ' ')) {
        event.preventDefault();
        event.stopPropagation();
        toggle(q);
      }
    }, true);
    window.addEventListener('scroll', () => { if (current) place(); }, {capture: true, passive: true});
    window.addEventListener('resize', () => { if (current) place(); });
    document.addEventListener('close', () => { if (current?.closest('dialog') && !current.closest('dialog[open]')) hide(); }, true);
  }

  function init() {
    descs = make('div', 'helpDescs');
    descs.hidden = true;
    document.body.append(descs);
    buildBubble();
    wire();
    scan();
    const own = node => node === bubble || node === descs || bubble.contains(node) || descs.contains(node);
    new MutationObserver(records => {
      if (records.every(record => own(record.target))) return;
      clearTimeout(scanTimer);
      scanTimer = setTimeout(scan, 120);
    }).observe(document.body, {childList: true, subtree: true});
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
