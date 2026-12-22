'use strict';

// First-run setup wizard modal for Python, Blender, MCP bridge, and optional GPU/AI checks.
window.setupWizard = (() => {
  const MCP_POLL_MS = 1500;
  const MCP_POLL_TIMEOUT_MS = 45000;
  const el = id => document.getElementById(id);

  let deps = null;
  let dialog = null;
  let bound = false;
  let autoOpened = false;
  let attemptedPath = null;
  let installInFlight = null;
  let autoInstallError = '';
  let lastPreflight = null;
  let mcpPollTimer = null;
  let mcpPollDeadline = 0;

  function setCardState(card, led, state) {
    for (const node of [card, led]) {
      if (!node) continue;
      node.classList.toggle('ready', state === 'ready');
      node.classList.toggle('busy', state === 'busy');
      node.classList.toggle('error', state === 'error');
    }
  }

  function setFeedback(message = '', tone = '') {
    const box = el('setupFeedback');
    if (!box) return;
    box.textContent = message;
    box.hidden = !message;
    if (tone === 'ok' || tone === 'error') box.dataset.tone = tone;
    else delete box.dataset.tone;
  }

  function setBusy(button, busy) {
    if (!button) return;
    button.disabled = Boolean(busy);
    button.setAttribute('aria-busy', String(Boolean(busy)));
  }

  function stopPolling() {
    if (mcpPollTimer) {
      clearTimeout(mcpPollTimer);
      mcpPollTimer = null;
    }
    mcpPollDeadline = 0;
  }

  function endpointOf(mcp) {
    return `${mcp?.host || '127.0.0.1'}:${mcp?.port || 9876}`;
  }

  // Strip Blender startup banner noise line-by-line so real diagnostic errors remain visible.
  function formatSnippet(raw) {
    const noiseRe = /^(?:TBBmalloc:.*|Blender \d+\.\d+.*|Read prefs:.*|Blender quit|AL lib:.*)$/i;
    const text = String(raw || '')
      .split(/\r?\n/)
      .map(line => line.trim())
      .filter(line => line && !noiseRe.test(line))
      .join(' ')
      .replace(/\s+/g, ' ')
      .trim();
    return text.length > 320 ? text.slice(0, 317) + '…' : text;
  }

  function buildAddonError(res, fallbackError) {
    const main = res?.error || formatSnippet(res?.output || res?.message) || fallbackError?.message || 'MCP add-on install failed.';
    return [main, res?.hint || ''].filter(Boolean).join(' ');
  }

  // Render the latest GET /api/setup preflight payload into the 4 cards and header dot.
  function render(pf) {
    if (!pf || typeof pf !== 'object') return;
    if (pf.blender?.path !== lastPreflight?.blender?.path || pf.mcpAddon?.connected) {
      autoInstallError = '';
    }
    lastPreflight = pf;

    const summary = pf.summary || {};
    const dot = el('setupDot');
    if (dot) dot.hidden = Boolean(summary.coreReady);

    const progress = el('setupProgress');
    if (progress) {
      const readyCount = summary.readyCount ?? 0;
      const totalCount = summary.totalCount ?? 4;
      progress.textContent = summary.ready ? `${readyCount}/${totalCount} ready` : `${readyCount}/${totalCount} set up`;
      progress.title = 'Checks include Python packages, Blender, the MCP add-on and a live MCP connection. GPU tools are optional.';
    }

    // Card 1: Python & Imaging
    const py = pf.python || {};
    const pkgs = pf.packages || {};
    const pyState = !py.ok ? 'error' : (pkgs.ok ? 'ready' : 'busy');
    setCardState(el('setupCardPython'), el('setupLedPython'), pyState);
    const pyTag = el('setupTagPython');
    if (pyTag) pyTag.textContent = py.ok && pkgs.ok ? 'Ready' : (!py.ok ? 'Python <3.10' : 'Missing packages');
    const pyMeta = el('setupPythonMeta');
    if (pyMeta) {
      const pyVer = py.version ? `Python ${py.version}` : 'Python';
      const installed = Array.isArray(pkgs.installed) ? pkgs.installed : (pkgs.ok ? ['pillow', 'numpy'] : []);
      const missing = Array.isArray(pkgs.missing) ? pkgs.missing : [];
      if (!py.ok) pyMeta.textContent = `${pyVer} · Python 3.10 or newer is required.`;
      else if (pkgs.ok) pyMeta.textContent = `${pyVer} · ${installed.length ? installed.join(', ') : 'pillow, numpy'} ready`;
      else pyMeta.textContent = `${pyVer} · Missing: ${missing.length ? missing.join(', ') : 'imaging packages'}`;
    }
    const installPkgs = el('setupInstallPkgs');
    if (installPkgs) installPkgs.hidden = !py.ok || Boolean(pkgs.ok);

    // Card 2: Blender Runtime
    const bl = pf.blender || {};
    const pm = bl.packageManager || {};
    const installs = Array.isArray(bl.installations) ? bl.installations : [];
    const downloadUrl = bl.downloadUrl || 'https://www.blender.org/download/';
    setCardState(el('setupCardBlender'), el('setupLedBlender'), bl.ok ? 'ready' : 'error');
    const blTag = el('setupTagBlender');
    if (blTag) blTag.textContent = bl.version ? `v${bl.version}` : (bl.ok ? 'Ready' : 'Missing');

    const pickerRow = el('setupBlenderPickerRow');
    const pickerSelect = el('setupBlenderSelect');
    if (pickerRow && pickerSelect) {
      if (installs.length > 1) {
        const opts = installs.map((item, i) => {
          const opt = document.createElement('option');
          opt.value = item.path;
          opt.textContent = `Blender ${item.version || 'Unknown'}${i === 0 && item.version ? ' (Latest)' : ''} — ${item.path}`;
          return opt;
        });
        const currentPath = bl.path || '';
        const matched = currentPath
          ? installs.find(item => String(item.path || '').toLowerCase() === currentPath.toLowerCase())
          : null;
        if (currentPath && !matched) {
          const customOpt = document.createElement('option');
          customOpt.value = currentPath;
          customOpt.textContent = `Custom — ${currentPath}`;
          opts.push(customOpt);
        }
        pickerSelect.replaceChildren(...opts);
        pickerSelect.value = matched ? matched.path : (currentPath || installs[0].path);
        pickerRow.hidden = false;
      } else {
        pickerRow.hidden = true;
      }
    }

    const blMeta = el('setupBlenderMeta');
    const override = el('setupBlenderOverride');
    if (override) override.hidden = !deps?.getSnapshot?.()?.envOverride;
    if (blMeta) {
      if (installs.length > 1) {
        blMeta.textContent = `${installs.length} versions found · Using ${bl.path || installs[0].path}`;
      } else if (bl.ok) {
        blMeta.textContent = bl.path || 'Blender installation detected and ready.';
      } else if (pm.available) {
        const pmLabel = pm.label || pm.name || 'package manager';
        blMeta.textContent = `Not found · Install via ${pmLabel}, browse to Blender, or download from ${downloadUrl}`;
      } else {
        blMeta.textContent = `Not found · Download from ${downloadUrl} or browse to an existing executable.`;
      }
    }
    const installBl = el('setupInstallBlender');
    if (installBl) {
      installBl.hidden = Boolean(bl.ok || !pm.available);
      if (pm.available) installBl.textContent = `Install via ${pm.label || pm.name || 'package manager'}`;
    }
    const dlBl = el('setupDownloadBlender');
    if (dlBl) {
      dlBl.href = downloadUrl;
      dlBl.hidden = Boolean(bl.ok);
    }

    // Card 3: Blender MCP Bridge (amber when Blender is ready and add-on simply isn't installed yet).
    const mcp = pf.mcpAddon || {};
    // Copying the add-on file can succeed even if Blender failed to enable it.
    const installFailed = Boolean(autoInstallError);
    const bridgeFailed = Boolean(mcp.startupStatus && mcp.startupStatus.ok === false && !mcp.connected);
    const mcpState = !installFailed && mcp.installed && mcp.connected
      ? 'ready'
      : ((installFailed || bridgeFailed) ? 'error' : (bl.ok ? 'busy' : 'error'));
    setCardState(el('setupCardMcp'), el('setupLedMcp'), mcpState);
    const mcpTag = el('setupTagMcp');
    if (mcpTag) {
      if (installFailed) mcpTag.textContent = 'Install failed';
      else if (bridgeFailed) mcpTag.textContent = 'Bridge error';
      else mcpTag.textContent = mcp.installed && mcp.connected ? 'Connected' : (mcp.installed ? 'Installed · Off' : 'Not installed');
    }
    const mcpMeta = el('setupMcpMeta');
    if (mcpMeta) {
      const mod = mcp.module || 'simpflow_mcp_addon';
      const endpoint = endpointOf(mcp);
      if (installFailed) mcpMeta.textContent = autoInstallError;
      else if (bridgeFailed) mcpMeta.textContent = `${mcp.startupStatus.message || 'MCP bridge failed to start.'} (endpoint ${endpoint})`;
      else if (mcp.installed && mcp.connected) mcpMeta.textContent = `${mod} connected on ${endpoint}`;
      else if (mcp.installed) mcpMeta.textContent = `${mod} on ${endpoint} · Click Launch Blender w/ MCP to connect.`;
      else if (!bl.ok) mcpMeta.textContent = `${mod} · ${endpoint} · Install Blender first.`;
      else if (mcp.bundledAvailable) mcpMeta.textContent = `${mod} · ${endpoint} · Click Install MCP Add-on.`;
      else mcpMeta.textContent = `${mod} · ${endpoint} · Bundled add-on unavailable.`;
    }
    const installButton = el('setupInstallAddon');
    if (installButton) {
      installButton.textContent = autoInstallError ? 'Retry Install MCP Add-on' : 'Install MCP Add-on';
      installButton.hidden = !bl.ok || (mcp.installed && !installFailed) || !mcp.bundledAvailable;
    }
    const launchMcp = el('setupLaunchMcp');
    if (launchMcp) launchMcp.hidden = !bl.ok || !mcp.installed || Boolean(mcp.connected);
    const testMcp = el('setupTestMcp');
    if (testMcp) testMcp.hidden = !bl.ok;

    // Card 4: Local GPU & Optional AI (always visually neutral; never inflates core readiness LEDs).
    const gpu = pf.gpu || {};
    const ollama = pf.ollama || gpu.ollama || null;
    const hasOllama = Boolean(
      gpu.ollamaAvailable ||
      (ollama && (ollama.running || ollama.installed || ollama.available || ollama.ok))
    );
    setCardState(el('setupCardGpu'), el('setupLedGpu'), '');
    const gpuMeta = el('setupGpuMeta');
    if (gpuMeta) {
      const ollamaNote = hasOllama
        ? `Ollama ${ollama?.running ? 'running' : 'detected'}${ollama?.version ? ` (${ollama.version})` : ''}`
        : '';
      if (gpu.hasGpu) {
        const gpuLabel = `${gpu.name || 'Local GPU'}${gpu.vram ? ` (${gpu.vram})` : ''}`;
        gpuMeta.textContent = ollamaNote ? `${gpuLabel} · ${ollamaNote}` : gpuLabel;
      } else if (ollamaNote) {
        gpuMeta.textContent = `CPU mode available · ${ollamaNote}`;
      } else {
        gpuMeta.textContent = 'CPU mode available · Optional local GPU/Ollama not detected.';
      }
    }

    const cont = el('setupContinue');
    if (cont) cont.textContent = summary.coreReady ? 'Enter simpFlow →' : 'Continue anyway →';
  }

  async function refresh({silent = false} = {}) {
    if (!deps?.api) return null;
    try {
      const pf = await deps.api('setup', undefined, {requireStudio: false});
      render(pf);
      return pf;
    } catch (error) {
      if (!silent) setFeedback(error.message || 'Could not check setup status.', 'error');
      return null;
    }
  }

  // Poll /api/setup every 1.5s (up to 45s) while waiting for Blender's MCP bridge to connect.
  function startMcpPolling() {
    stopPolling();
    mcpPollDeadline = Date.now() + MCP_POLL_TIMEOUT_MS;
    const poll = async () => {
      if (!dialog?.open || Date.now() >= mcpPollDeadline) {
        const timedOut = dialog?.open && Date.now() >= mcpPollDeadline;
        stopPolling();
        if (timedOut) {
          setFeedback('Blender is still loading — click Test connection once it finishes opening.');
        }
        return;
      }
      const pf = await refresh({silent: true});
      if (!dialog?.open) {
        stopPolling();
        return;
      }
      if (pf?.mcpAddon?.connected) {
        stopPolling();
        setFeedback(`Connected to ${endpointOf(pf.mcpAddon)}.`, 'ok');
        await deps?.refreshStudio?.();
        return;
      }
      if (dialog?.open) mcpPollTimer = setTimeout(poll, MCP_POLL_MS);
    };
    mcpPollTimer = setTimeout(poll, MCP_POLL_MS);
  }

  function close() {
    stopPolling();
    if (dialog?.open) dialog.close();
  }

  // Automatic checks, retries and Settings share one write operation per Blender runtime.
  async function installAddon(pf = lastPreflight, {manual = false} = {}) {
    const path = pf?.blender?.path || '';
    if (installInFlight) {
      if (path === attemptedPath) return installInFlight;
      await installInFlight;
      const current = await refresh({silent: true});
      if (current?.blender?.path === path) return installAddon(current, {manual});
      return;
    }
    if (!manual && (!pf?.blender?.ok || pf.mcpAddon?.installed ||
        !pf.mcpAddon?.bundledAvailable || attemptedPath === path)) return;
    attemptedPath = path;
    const buttons = ['setupInstallAddon', 'installMcpAddonSettings', 'setupBlenderSelect',
      'setupBrowseBlender', 'setupRescanBlender'].map(el).filter(Boolean);
    const disabled = buttons.map(btn => btn.disabled);
    buttons.forEach(btn => { btn.disabled = true; });
    try {
      installInFlight = runAddonInstall();
      return await installInFlight;
    } finally {
      installInFlight = null;
      buttons.forEach((btn, i) => { btn.disabled = disabled[i]; });
    }
  }

  // Keep a failure actionable even if the server returned an HTTP 200 diagnostic.
  async function runAddonInstall() {
    autoInstallError = '';
    setCardState(el('setupCardMcp'), el('setupLedMcp'), 'busy');
    if (el('setupTagMcp')) el('setupTagMcp').textContent = 'Installing…';
    if (el('setupMcpMeta')) el('setupMcpMeta').textContent = 'Enabling the bundled add-on in Blender…';
    setFeedback('Installing bundled Blender MCP add-on…');
    try {
      const res = await deps.api('setup/install-mcp-addon', {}, {requireStudio: false});
      if (res?.ok === false) autoInstallError = buildAddonError(res);
      if (res?.preflight) render(res.preflight);
      else await refresh({silent: true});
      await deps.refreshStudio?.();
      if (res?.ok === false) throw new Error(buildAddonError(res));
      const message = lastPreflight?.mcpAddon?.connected
        ? 'MCP add-on installed and connected.'
        : 'MCP add-on installed. Launch Blender with MCP to connect.';
      setFeedback(message, 'ok');
      return {ok: true, message};
    } catch (error) {
      autoInstallError = buildAddonError(null, error);
      if (lastPreflight) render(lastPreflight);
      setFeedback(autoInstallError, 'error');
      return {ok: false, message: autoInstallError};
    }
  }

  // Browse and the version picker both save the selected executable before installing.
  async function selectBlender(path) {
    if (!path) return;
    stopPolling();
    setFeedback('Saving default Blender version…');
    const defaults = deps.runtimeDefaultsFrom(deps.getSnapshot());
    await deps.api('runtime', deps.runtimePayloadFrom({...defaults, blenderPath: path}), {requireStudio: false});
    await deps.refreshStudio?.();
    const pf = await refresh();
    if (!pf) return;
    if (deps.getSnapshot()?.envOverride) {
      setFeedback('Selection saved. BLENDER_PATH still overrides the saved version.');
      return;
    }
    setFeedback('Saved Blender version.', 'ok');
    await installAddon(pf);
  }

  function open() {
    dialog = dialog || el('setupSplash');
    if (!dialog) return;
    if (!bound) {
      bindListeners();
      bound = true;
    }
    setFeedback('');
    if (lastPreflight) render(lastPreflight);
    if (!dialog.open) dialog.showModal();
    refresh({silent: true}).then(pf => {
      if (pf && dialog.open) installAddon(pf);
    });
  }

  function dismissAndClose() {
    stopPolling();
    if (dialog?.open) dialog.close();
    Promise.resolve(deps?.api?.('setup/dismiss', {dismissed: true}, {requireStudio: false}))
      .then(res => {
        if (res?.preflight) render(res.preflight);
      })
      .catch(() => {
        // Closing must always succeed even if the local server is briefly unreachable.
      });
  }

  async function runAction(button, fn) {
    setBusy(button, true);
    setFeedback('');
    try {
      await fn();
    } catch (error) {
      setFeedback(error.message || 'Action failed.', 'error');
    } finally {
      setBusy(button, false);
    }
  }

  function bindListeners() {
    dialog = dialog || el('setupSplash');
    if (!dialog) return;

    dialog.onclose = stopPolling;
    dialog.oncancel = event => {
      event.preventDefault();
      dismissAndClose();
    };

    const onClick = (id, handler) => {
      const node = el(id);
      if (node) node.onclick = handler;
    };

    onClick('setupSkip', dismissAndClose);
    onClick('setupContinue', dismissAndClose);
    onClick('closeSetup', dismissAndClose);

    onClick('setupRecheck', () => runAction(el('setupRecheck'), async () => {
      const pf = await refresh({silent: true});
      await deps?.refreshStudio?.();
      if (pf) setFeedback('Environment checks updated.', 'ok');
    }));

    onClick('setupInstallPkgs', () => runAction(el('setupInstallPkgs'), async () => {
      setFeedback('Installing required Python packages…');
      const res = await deps.api('setup/install-packages', {}, {requireStudio: false});
      if (res.preflight) render(res.preflight);
      else await refresh({silent: true});
      await deps?.refreshStudio?.();
      const snippet = formatSnippet(res.output || res.message);
      if (res.ok === false) {
        setFeedback(snippet || 'Package install failed.', 'error');
      } else {
        setFeedback(snippet || 'Python imaging packages installed.', 'ok');
      }
    }));

    onClick('setupRescanBlender', () => runAction(el('setupRescanBlender'), async () => {
      setFeedback('Scanning for Blender installations…');
      const res = await deps.api('runtime/scan', {}, {requireStudio: false});
      const pf = await refresh({silent: true});
      await deps?.refreshStudio?.();
      const count = Array.isArray(res.installations) ? res.installations.length : 0;
      setFeedback(
        count ? `Found ${count} Blender installation${count === 1 ? '' : 's'}.` : 'No Blender installations found.',
        count ? 'ok' : ''
      );
      if (pf) await installAddon(pf);
    }));

    onClick('setupBrowseBlender', () => runAction(el('setupBrowseBlender'), async () => {
      const res = await deps.api('pick-path', {kind: 'blender', title: 'Select Blender executable'}, {requireStudio: false});
      await selectBlender(res?.path);
    }));

    onClick('setupInstallBlender', () => runAction(el('setupInstallBlender'), async () => {
      setFeedback('Starting Blender installation…');
      const res = await deps.api('setup/install-blender', {method: 'auto'}, {requireStudio: false});
      const detail = res.message || formatSnippet(res.output) || (res.command ? `Run: ${res.command}` : 'Installer launched.');
      if (res.ok === false) {
        setFeedback(detail || 'Could not launch Blender installer.', 'error');
      } else {
        setFeedback(`${detail} After installation finishes, click Rescan.`, 'ok');
      }
    }));

    onClick('setupInstallAddon', () => installAddon(lastPreflight, {manual: true}));

    onClick('setupLaunchMcp', () => runAction(el('setupLaunchMcp'), async () => {
      setFeedback('Launching Blender with MCP…');
      const res = await deps.api('blender/launch', {withMcp: true}, {requireStudio: false});
      if (res?.addonError) {
        setFeedback(
          `Launched Blender (add-on warning: ${res.addonError}${res.addonHint ? ' ' + res.addonHint : ''}) — waiting for session bridge…`,
          'error'
        );
      } else {
        setFeedback('Waiting for Blender MCP bridge to connect…', 'ok');
      }
      startMcpPolling();
    }));

    onClick('setupTestMcp', () => runAction(el('setupTestMcp'), async () => {
      const pf = await refresh({silent: true});
      if (!pf) {
        setFeedback('Could not check MCP connection.', 'error');
        return;
      }
      const endpoint = endpointOf(pf.mcpAddon);
      if (pf.mcpAddon?.connected) {
        setFeedback(`Connected to ${endpoint}`, 'ok');
        await deps?.refreshStudio?.();
      } else {
        setFeedback(`Not yet connected on ${endpoint} — click Launch Blender w/ MCP.`, 'error');
      }
    }));

    onClick('setupMcpSettings', () => {
      close();
      deps?.openMenu?.('connection');
    });

    const blSelect = el('setupBlenderSelect');
    if (blSelect) {
      blSelect.onchange = () => runAction(blSelect, async () => {
        try {
          await selectBlender(blSelect.value);
        } catch (error) {
          if (lastPreflight) render(lastPreflight);
          throw error;
        }
      });
    }

    onClick('setupOpenModels', () => {
      close();
      deps?.openMenu?.('models');
    });
  }

  async function init(nextDeps) {
    deps = nextDeps;
    dialog = el('setupSplash');
    if (!bound) {
      bindListeners();
      bound = true;
    }
    const pf = await refresh({silent: true});
    if (!autoOpened) {
      autoOpened = true;
      if (pf?.summary?.showSplash === true && !el('preferences')?.open && !el('zoom')?.open) {
        open();
      }
    }
    return pf;
  }

  return {init, open, close, refresh, installAddon, getPreflight: () => lastPreflight};
})();
