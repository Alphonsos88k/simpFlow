# simpFlow

[![CI](https://github.com/Alphonsos88k/simpFlow/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Alphonsos88k/simpFlow/actions/workflows/ci.yml)
[![Version](https://img.shields.io/badge/version-unreleased-blue)](https://github.com/Alphonsos88k/simpFlow/releases)
[![semantic-release](https://img.shields.io/badge/semantic--release-conventional-e10079)](https://github.com/semantic-release/semantic-release)
![Windows](https://img.shields.io/badge/platform-Windows-0078D4)
![Linux](https://img.shields.io/badge/platform-Linux-FCC624)
[![License: GPL v3 or later](https://img.shields.io/badge/license-GPL--3.0--or--later-blue)](LICENSE)

A local Blender studio for turning an illustration or 3D mesh into a reusable rendered scene. It ships with a procedural courier demo, local **Pillow + NumPy volumetric image-to-3D sculpting**, **`.glb`/`.gltf`/`.obj` mesh import**, an optional local **3D AI endpoint** hook, **6 JSON style templates**, and a **natural-language custom style compiler**. Full back-angle AI view synthesis and local open-weight Hunyuan3D/TRELLIS GPU adapters remain future Phase 2 work.

## First run

Install Python 3.10+ and [Blender](https://www.blender.org/download/). The kickoff proof used Blender 3.0.0 on Windows with Cycles CPU; Blender 3.x/4.x/5.x compatibility paths are implemented, and Linux/newer releases require local verification. No Node build, API key, or Blender MCP add-on are required. Optional local Python packages (`numpy`, `Pillow`, `requests`) power image upload validation, volumetric sculpting, and the optional reconstruction endpoint client.

- Windows — double-click [launch.bat](launch.bat) or run `.\launch.bat`.
- Linux — run `sh launch.sh` with Python 3.10+ on PATH.
- Both — when run with no arguments, the launcher runs `studio.py setup --check` (read-only check; prompts `[y/N]` interactively only when core tools are missing), then opens the studio at [localhost:8765](http://127.0.0.1:8765/). Pass CLI arguments straight through to `studio.py`.

On first visit (when core tools such as the bundled MCP add-on are missing and setup hasn't been dismissed), the **Studio Setup** splash wizard opens automatically to guide you through Python/imaging packages (`pillow`, `numpy`), Blender runtime detection/install, installing the bundled loopback **simpFlow Blender MCP Bridge** (`src/blender/simpflow_mcp_addon.py`), and launching Blender w/ MCP. Nothing installs without your click. Reopen it anytime via **Setup** in the header or **Settings → General → Open setup wizard…**.

The desktop launchers start or reuse a background service at [localhost:8765](http://127.0.0.1:8765/), automatically restarting a stale background daemon when backend files change. Open [Settings](http://127.0.0.1:8765/#settings) (`Ctrl+,`) to configure four tabs with a **Cancel** / **Save** / **Save & close** footer:

- **General** — set the project name, live-preview **Tokyo Night** or **Monokai**, and save default camera angle, cap toggle, detail tier, style template, and render engine.
- **Blender** — inspect the active version, enter a path or use **Browse…** (native OS picker), click **Auto** to return to auto-detection, **Scan for Blender** to list detected installs newest-first and switch with **Use**, or **Launch Blender** to open desktop Blender detached. Saved settings persist to `.studio/runtime.json`. Setting `BLENDER_PATH` overrides the saved path until unset.
- **Blender MCP (optional)** — configure an optional MCP command (with **Browse…**), arguments, and add-on socket host/port (defaults `127.0.0.1:9876`, overridable via `BLENDER_MCP_HOST` and `BLENDER_MCP_PORT`). Use **Test connection**, **List MCP tools**, or **Launch w/ MCP** (passes `src/blender/startup.py` to auto-enable and start the add-on server). **Blender MCP is optional and is NOT required in T3 Code for Phase 0.**
- **3D Models** — choose a reconstruction mode, configure an optional local **3D AI endpoint URL** (`reconstructEndpoint`, e.g. a local TripoSR/Hunyuan3D/Shap-E HTTP service), and set an optional local **Ollama model** (`ollamaModel`) to assist custom style compilation.

Across the workspace, the caption identifies the actual image shown and **Swap cap & render** reverses the visible cap state:

- **Header** — edit the **Project name** inline (persists to `.studio/runtime.json`).
- **Step 1 · Inspiration** — keep the courier sample, upload a PNG/JPEG/WebP image for local 3D volumetric sculpting (or optional AI endpoint), or click **Import 3D mesh (.glb/.obj)** to upload a `.glb`/`.gltf`/`.obj` file. Attach optional **Influence images** (0–100% strength sliders; persisted as `{name, weight}` metadata in `recipe.json`), tweak the sampled accent via picker or `#rrggbb` hex input, write direction notes, and pick a **Style** (including **Custom** with **Preview style** & **Save preset**) and **Detail** tier (`Low · 1K`, `Medium · 2K`, `High · 4K`).
- **Step 2 · Creative direction** — edit all 5 channel colors via swatches or `#rrggbb` hex inputs, tune **Width scale** and **Height scale** proportions (`0.75×`–`1.35×`), update direction notes, and click **Approve & continue →** (edits reopen review).
- **Step 3 · Blender studio** — pick the **3D Source** (`Built-in Courier demo`, `Uploaded image → 3D Sculpt`, `Imported 3D mesh (.glb/.obj)`, or `Local 3D AI endpoint`); adjust camera yaw (`-180°` to `+180°`), **Elevation** (`-20°` to `45°`), and **Zoom / Scale** (`2.5`–`8.5`, step `0.05`); toggle the cap across four sockets (`head_top`, `neck`, `hand_L`, `hand_R`) and three poses (`neutral`, `cheer`, `action`); choose an **Engine** (`Cycles · CPU`, `Cycles · GPU (OptiX)`, `Cycles · GPU (CUDA)` with automatic CPU retry fallback, or `EEVEE · Fast`), **Detail** (`Low`/`Medium`/`High`), **Style** (6 built-in templates + custom presets `config/styles/custom_*.json` + inline **Custom** compiler), **Resolution**, **Samples**, and **Exposure** (`-3` to `+3` EV, step `0.05`). Click **Render scene**, **Swap cap & render**, or **Send to live Blender (MCP)** to open the latest `scene.blend` in a running Blender instance.

The first build archives an immutable `dense.blend` and bakes the chosen tier mesh and four maps (`Low` 1K, `Medium` 2K, `High` 4K). Subsequent camera, pose, socket, style, or cap snaps reuse the cached tier checkpoint. Open `outputs/runs/<id>/scene.blend` in Blender to inspect the scene and Parts Tray. The UI remains reachable if Blender is absent and shows the download link.

## Commands

| Run from the project root | Effect |
| --- | --- |
| `python studio.py doctor` | Locate Blender and print full preflight readiness |
| `python studio.py setup` | Check Python, packages, Blender, and MCP add-on (`--check`, `--json`, `--non-interactive`) |
| `python studio.py render` | Render saved preferences and print the run directory |
| `python studio.py restart` | Restart the local studio service |
| `python studio.py stop` | Stop the running background studio server for this checkout |
| `python -m unittest discover -s tests -v` | Run local checks, including saved artifacts if available |

To override Blender discovery without editing `.studio/runtime.json`, set `BLENDER_PATH` to the full executable path before starting the server; use `BLENDER_MCP_HOST` and `BLENDER_MCP_PORT` to override the MCP target. Step 3 renders need Blender open with the MCP add-on, and each finished scene opens there. Discovery checks PATH, common Windows installation folders, and conventional Linux/macOS paths. Developers can bypass the MCP requirement with the hidden debug flag; see [architecture](docs/ARCHITECTURE.md). Keep the loopback service private.

## Project map

| Directory | Responsibility |
| --- | --- |
| [config](config) and [assets](assets) | Example recipe, 6 built-in + saved `custom_*.json` style recipes (`config/styles/`), and courier SVG |
| [src/blender](src/blender) | Blender character, sockets/poses, tiered/generic baking (`optimize`/`optimize_generic`), `construct_custom`, staging, runner, bundled loopback MCP add-on (`simpflow_mcp_addon.py`), and MCP startup hook (`startup.py`) |
| [src/web](src/web) | Local 3-step studio UI with scrollable sticky configuration menus, **Studio Setup** splash (`setup.js`), 4-tab Settings modal, and custom style panel |
| [lib](lib) and [server](src/server.py) | Preflight/semi-auto setup (`setup.py`), volumetric sculpt & endpoint client (`reconstruct.py`), style compiler (`style_compiler.py`), MCP client (`mcp_client.py`), runtime/uploads, locks, shared atomic storage (`storage.py`), optional local add-ons (`extensions.py`), and HTTP API |
| [scripts](scripts) and [tests](tests) | Repeatable proof and regression checks |
| `outputs/` | Content-addressed uploads (`uploads/`), asset caches (`assets/`), per-snap recipes, scenes, PNGs, and logs (`runs/`) |

Start with [the charter](docs/STUDIO.md) and [the roadmap](docs/PLAN.md). Read the [architecture](docs/ARCHITECTURE.md) for boundaries and the [verification guide](docs/VERIFY.md) for acceptance checks.

## License

simpFlow is free software under the [GNU General Public License v3.0 or later](LICENSE), the license family Blender uses. Images and scenes you make with it are yours.
