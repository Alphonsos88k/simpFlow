# Local verification

1. Run `python studio.py doctor`. Check the reported binary. A nonexistent BLENDER_PATH should produce the official Blender download URL. Unset the override after this test.
2. Run `python scripts/proof.py` from the project root. It saves a hatless −32° view and a +17° view with the cap. It changes the last successful preview and leaves saved preferences untouched.
3. Run `python -m unittest discover -s tests -v`.

   The artifact check skips until both cap states exist. Inspect the PNGs for a detached cap, material noise and framing. Expect the hatless version to show no tray pieces. Check for silhouette issues at oblique angles, especially the strap above the flipper.
4. Start the app. In Settings (`Ctrl+,`), save a different camera angle and theme. Reload to confirm persistence. Verify that the preview caption retains the previous render settings until rendering. Click **Swap cap & render** twice and check that the rendered cap state changes each time.
5. Verify the **Settings** modal across all four tabs and footer actions:
   - On **General**, confirm **Appearance** (`Tokyo Night` / `Monokai`) previews immediately and restores the saved theme on **Cancel** (`Esc`); edit **Project name** and render defaults and test **Save** (`Ctrl+Enter`) vs **Save & close** (`Ctrl+Shift+Enter`).
   - On **Blender**, click **Scan for Blender**, confirm detected binaries list newest-first, switch versions via **Use**, test **Browse…** (native executable dialog), **Auto**, and **Launch Blender** (opens detached desktop Blender), and verify `BLENDER_PATH` shows the environment override notice when set.
   - On **Blender MCP**, edit command, arguments, host, and port (or pick an executable with **Browse…**), click **Test connection**, **List MCP tools**, and **Launch w/ MCP** (loads `src/blender/startup.py`), and confirm it reports connected/tools vs off cleanly while local rendering works without any MCP server running.
   - On **3D Models**, verify reconstruction mode, optional local **3D AI endpoint URL** (`reconstructEndpoint`), and optional **Ollama model** (`ollamaModel`) persist cleanly to `.studio/runtime.json`.
6. Verify editable controls across **Steps 1–3**:
   - In **Step 1 (Inspiration)**, test loading a local reference image (PNG/JPEG/WebP), importing a `.glb`/`.gltf`/`.obj` mesh, adding/removing **Influence images** (0–100% strength sliders; verify `{name, weight}` persists in `recipe.json`), editing the sampled accent `#rrggbb` hex field, and checking that **Style** and **Detail** stay synced with Step 3.
   - In **Step 2 (Creative direction)**, edit swatch `#rrggbb` hex values and **Width scale** / **Height scale** proportions (`0.75×`–`1.35×`), verify edits reopen approval, and test **Restore defaults**.
   - In **Step 3 (Blender studio)**, test **3D Source** switching (`Built-in Courier demo`, `Uploaded image → 3D Sculpt`, `Imported 3D mesh (.glb/.obj)`, and optional `Local 3D AI endpoint`), the 6 built-in **Style** templates, **Custom** style compilation (**Preview style** + **Save preset** to `config/styles/custom_*.json`), **Detail** tiers (`Low · 1K`, `Medium · 2K`, `High · 4K`, confirming `dense.blend` stays intact in `outputs/assets/<key>/`), **Engine** options (including GPU→CPU fallback behavior), **Cap socket**, **Pose**, camera **Elevation** / **Zoom / Scale** (`step="0.05"`), **Resolution**, **Samples**, **Exposure** (`step="0.05"`), and **Send to live Blender (MCP)** when a live Blender MCP socket is listening.
7. Verify the **hidden debug flag and MCP gate**:
   - Confirm `python studio.py --help` hides `--debug`/`--no-debug`, `python studio.py render --no-debug` fails cleanly without launching Blender when MCP is down, and no debug UI or `dataset.debug` leaks in Step 3 (`/#studio`).
8. Verify **semi-automatic setup wizard, bundled MCP add-on & scrollable menus**:
    - Run `python studio.py setup --check --json` and `python studio.py doctor` to verify Python 3.10+, `pillow`/`numpy`, Blender path/package manager, MCP add-on status, and optional GPU/Ollama (confirm zero `debug` keys in JSON output).
    - Run `launch.bat` / `launch.sh` with no arguments (runs `studio.py setup --check` before opening) and confirm CLI arguments pass straight through without misleading Python-version messages.
    - Open `http://localhost:8765/` with no `.studio/setup.json`: confirm `#setupSplash` auto-opens once (even when core tools are installed) with 4 cards (`01` Python, `02` Blender, `03` Blender MCP Bridge, neutral `04` Optional GPU/Ollama), `2/4 ready` matching green LEDs, and instant permanent dismissal on `Esc`, `×`, `Skip for now`, or `Continue`. Reload to confirm dismissal persisted, then re-enable via **Settings → General → Show setup splash on startup** (or reopen via header **Setup** / **Open setup wizard…**). In non-debug mode without MCP connected, verify `#appMcpWall` blocks Steps 1–3 until MCP connects.
    - Verify `.inspector` configuration boxes across Steps 1, 2, and 3 have bounded max-height with `overflow-y: auto` and sticky `<h2>` headers + `.actions` footers across wide desktop, split panes, and mobile.
9. Verify **selective `409` concurrency** and **Blender 3.x/4.x/5.x compatibility**:
   - While a render is running, confirm non-blocking endpoints (`/api/upload`, `/api/upload-mesh`, `/api/pick-path`, `/api/styles/compile`, `/api/settings`, `/api/runtime/scan`, `/api/mcp/tools`, `/api/blender/launch`) still respond while `/api/runtime`, `/api/styles/save`, and `/api/render` return `409 Conflict`.
   - Confirm Cycles GPU renders retry automatically on CPU if the GPU backend throws `RuntimeError`, and verify `recipe.json` records `sourceMode`, `uploadId`, `customStyle`, `influences`, and `meshPath`/`texturePath` accurately.

## Evidence and limits

The kickoff machine ran the integrated proof in Blender 3.0.0 with Python 3.10.11 on the host, Node 26.1.0 for JavaScript checks, and an NVIDIA GeForce RTX 4080 reporting 16,376 MiB. Cycles used CPU for baking and rendering. No GPU inference was measured. The Windows launcher was exercised and the shell launcher syntax checked using Git Bash. Linux runtime and newer Blender releases have not been verified.

### Verified runs

- **Standalone export (2026-12-21):** the test suite passes in a clean checkout with nothing else installed. The render comparison skips there because it needs saved renders.
- **Backgrounds (Blender 3.0.0 headless, `256×256`):** solid, gradient, cover-fit image and transparent PNG blending over `bgColor` rendered correctly.
- **Subject isolation:** GrabCut kept the full figure of `test_hero.png` (26% coverage) with no sky or grass left.
- **Setup wizard:** the bundled MCP add-on registered and unregistered in headless Blender 3.0.0. The splash opens once and stays dismissed after a reload.
- **MCP gate:** `python studio.py render --no-debug` with the add-on port closed exits `1` without starting Blender.
- **Courier proof (`python scripts/proof.py`, Medium, `864×864`):** 55,696 dense triangles, 33,264 bare and 41,748 with the cap.
- **Image-to-3D:** an 18,000-triangle Low sculpt from 29,316 dense triangles, and a neck-socket courier at 22,348.

### Deferred

- Smooth and dilate alpha edges on volumetric sculpts.
- Give the `neck` cap socket more clearance from the chest and strap.
- Guard the High subdivision ceiling in `optimize_generic()` for 24k–29.9k-quad meshes.
- Retry Windows `PermissionError` in `save_custom_style()`.
- Add back-angle AI, ComfyUI and Hunyuan3D adapters.
