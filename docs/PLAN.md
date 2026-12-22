# Roadmap and handoff

Read [STUDIO.md](STUDIO.md) first. Update this file when a checkpoint changes.

## Status

| Phase | Status | Next step |
| --- | --- | --- |
| [Phase 0: local proof and upgrade waves](#phase-0-local-proof-and-upgrade-waves) | ✅ Done, two items open | Phase 3 MCP director loop and Phase 1 polish |
| [Phase 1: make the Blender path reusable](#phase-1-make-the-blender-path-reusable) | ⏳ Planned | Harden `optimize_generic()` |
| [Phase 2: web studio and adapters](#phase-2-web-studio-and-adapters) | ⏳ Planned | First local GPU model benchmark |
| [Phase 3: refinement](#phase-3-refinement) | 💤 Later | Eight-view contact sheet and scored iterations |

<br>

---

## Phase 0: local proof and upgrade waves

✅ Done, except the Phase 3 MCP director loop and the Phase 1 polish items.

<details open><summary><b>Phase 0 checklist</b></summary>

- [x] Hidden debug flag and MCP gate. Normal mode needs Blender MCP to render (409 `mcp_required`, an "Open Blender" card in Step 3). Debug mode (`SIMPFLOW_DEBUG`, `.studio/settings.json` `debug`, `--debug`) keeps headless renders and is invisible in the UI (`body.dataset.debug` removed). Finished scenes open in live Blender (`liveSync`).
- [ ] Phase 3 MCP director loop: an LLM reads multi-angle renders and adjusts materials, lighting and pose through Blender MCP. This is what will loosen the stiff template look; MCP alone is only the transport.
- [x] Headless Blender 3.0.0 procedural SVG courier with 6 built-in JSON style templates (`courier`, `pixar_sss`, `synthwave`, `realism`, `cel_anime`, `flat_2d`), Cycles (CPU / CUDA / OptiX with GPU→CPU retry fallback) and EEVEE routing, `Low` (1K) / `Medium` (2K) / `High` (4K) optimization and 4-pass Cycles texture transfer preserving immutable `dense.blend`, 4 cap sockets (`head_top`, `neck` `z=-.08`, `hand_L`, `hand_R`), 3 non-destructive poses (`neutral`, `cheer`, `action`), width/height proportion scaling, and Blender 3.x/4.x/5.x compatibility helpers.
- [x] Kickoff proof baseline verified (`python scripts/proof.py`: `55,696` dense bare triangles, `33,264` optimized bare `20261218-133220-d2846f`, `41,748` equipped reused `20261218-133303-6f9371`).
- [x] Three-step web studio (editable palette hex, proportions, `{name, weight}` influence metadata persisted in `recipe.json`, `0.05`-step camera scale/exposure), 4-tab Settings modal (`General`, `Blender`, `Blender MCP`, `3D Models`), detached Blender launcher (`src/blender/startup.py`, `POST /api/blender/launch`), live Blender MCP client (`lib/mcp_client.py` TCP addon socket + stdio JSON-RPC `tools/list` + `Send to live Blender (MCP)`), selective `409` concurrency gate, Windows atomic I/O hardening, strict `read_json` retry errors, and daemon lifecycle CLI (`serve`, `restart`, `stop`, `doctor`, `render`).
- [x] Local volumetric relief sculpting (`lib/reconstruct.py`, upright OBJ import `axis_forward="Y", axis_up="Z"`, verified `20261218-133147-7c0667` on dark olive claymation), `.glb`/`.gltf`/`.obj` mesh import (`dataBase64`/`dataUrl`, 48 MB), optional HTTP `reconstructEndpoint` client, and custom natural-language 3D style compiler (`lib/style_compiler.py`, `olive` token, live `SSS` + 5-swatch preview, atomic save returning `saved.id`).
- [x] Semi-automatic setup wizard, bundled MCP add-on & scrollable menus:
  - **Bundled MCP add-on:** `src/blender/simpflow_mcp_addon.py` (loopback-only `127.0.0.1:9876`, main-thread `bpy.app.timers` queue, `get_scene_info` / `execute_code`, N-panel, restart/cancellation-safe) + `src/blender/startup.py` (prefers `simpflow_mcp_addon` ahead of third-party copies).
  - **Preflight & launchers:** `lib/setup.py` (separate `.studio/setup.json`, allowlisted `pillow`/`numpy`, OS pkg manager detection, atomic add-on install, zero `debug` leak), `studio.py setup` / `doctor`, and `launch.bat` / `launch.sh` Python 3.10+ + `setup --check` preflight.
  - **First-time splash, full-app MCP gate & scrollable menus:** `<dialog id="setupSplash">` (`src/web/setup.js`, header `Setup •`, Settings → General `Show setup splash on startup` toggle + `Open setup wizard…`) always shows once until dismissed (`Esc`, `×`, **Skip for now**, or **Enter simpFlow →** persists `dismissed: true` permanently until re-enabled in Settings); regular users without MCP connected see the full-app `#appMcpWall` gate blocking Steps 1–3; max-height `overflow-y: auto` `.inspector` configuration boxes with sticky headers/footers across Steps 1–3 on desktop, split-pane, and mobile.
- [x] GrabCut isolation, background swapper, auto-palette and help tooltips:
  - **Subject isolation (`lib/reconstruct.py`, `src/server.py`, `lib/runtime.py`, `src/web/isolate.js`):** OpenCV GrabCut (`cv2` 4.10.0) with multi-zone Lab border seeding, exterior-connected `ext_bg` + salient bbox `GC_PR_FGD` full-body bridging (`test_hero.png`: `26.2%` coverage, all 8 body parts kept, sky/grass removed), interactive Box/Keep/Remove brush editor feeding Step 3 `image_to_3d_obj(..., hints=...)`, honest `method` reporting (`alpha`/`grabcut`/`flood`/`ellipse`), and border-flood fallback.
  - **Swappable Studio Backgrounds (`src/blender/stage.py`, `lib/runtime.py`, `src/server.py`, `src/web/index.html`, `src/web/app.js`, `src/web/style.css`):** `backgroundMode` supporting `studio` (arch), `solid`, `gradient` (+ 6 one-click presets), cover-fit packed `image` (with PNG alpha blended over `bgColor`), and `transparent` alpha; `Is Camera Ray` preserves style GI lighting; `job.rendered` hydrates all 4 background fields on reload; empty Custom-image submit rejected client- and server-side. Proven in headless Blender 3.0.
  - **Creative Direction & Courier cap (`src/web/direction.js`, `src/web/inspiration.js`, `src/web/index.html`, `src/web/app.js`):** Step 2 displays the uploaded image / isolated cutout instead of the Courier penguin with auto-sampled palette and unclipped `CUTOUT PALETTE` chips; Courier cap moved to Step 2 → **Accessories**, off by default for uploaded images and imported meshes.
  - **Plain-English `?` hover tooltips (`src/web/help.js`):** 75 main-app tooltips across Header/Steps 1–3/Settings/Setup.
- [x] Rounded sculpts and separate parts, no AI model (2026-12-21): the web app sculpts pictures as blocky, human or rounded volumes with sharp original colors (`lib/sculpt.py`, `lib/body.py`). The parts engine (`lib/parts.py`, `lib/anatomy.py`) builds a character from a front/side/back sheet with separate eyes, hair, ears, hands and clothes plus ink outlines. Measured against the test character's own drawings: color match 93% front, 88% side, 93% back.
- [ ] Connect the parts engine to the web app: turnaround-sheet upload, a way to mark or suggest parts, `scipy` and `opencv-python` in setup, separate mouth, teeth and tongue, cache keys for the parts files. Pending decision: a local image model for "Imagine fill" on cropped pictures.
- [ ] Phase 1 polish & AI adapters: volumetric sculpt rim edge-dilation/smoothing, further `neck` cap forward clearance vs. chest/strap, `optimize_generic()` High subsurf ceiling guard for `24k–29.9k`-quad meshes, Windows retry in `save_custom_style()`, and full back-angle AI / ComfyUI / Hunyuan3D / TRELLIS adapters.

</details>

<br>

---

## Phase 1: make the Blender path reusable

⏳ Planned. Generic optimization, style validation, rigging and self-contained recipes.

<details open><summary><b>Phase 1 steps</b></summary>

1. Harden `optimize_generic()` beyond single-mesh Decimate/Smart UV projection by adding input validation, face and silhouette masks, QuadriFlow option, and four-pass transfer benchmarks across varied non-ellipsoid characters and scenic props (keeping `dense.blend` immutable).

| Detail | Triangle target | Maps | Policy |
| --- | --- | --- | --- |
| Low | 10–25k | 1K | aggressive |
| Medium (default) | 30–80k | 2K | balanced |
| High | 80–200k | 4K | preserve detail, still optimize and bake |

2. Validate the 6 built-in style recipes and saved `custom_*.json` presets with multi-angle render fixtures on imported/sculpted assets as well as the courier (comparing face normals before/after smoothing, proxy Data Transfer, and exposed outline thickness controls).
3. Enforce neutral A-pose, evaluate Rigify and auto-rig options, and bind `neck`, `hand_L`, `hand_R`, and `head_top` sockets to bones (extending the rigid sockets and `neutral`/`cheer`/`action` poses). Test glove and hat rigid snaps, scarf or clothing shrink-wrap/surface-deform, and floating tray exclusion through a complete orbit.
4. Make recipes self-contained by pinning source, model, seed, exact style, engine and assets. Test rollback and resnap after a template changes. Add Poly Haven and Sketchfab provenance. Expand live Blender MCP workflows only where interactive editing adds clear value.

</details>

<br>

---

## Phase 2: web studio and adapters

⏳ Planned. Local GPU benchmarks, view synthesis and branch history.

<details open><summary><b>Phase 2 steps</b></summary>

- First local GPU model benchmark uses **one stylized illustration**. Measure peak VRAM, elapsed time, silhouettes from three angles, face fidelity, part isolation and artifacts. Test sequential unloaded stages on the 4080 before promising any local model fit.
- Prototype local ComfyUI and FLUX for direction and back-angle view synthesis, and compare open-weight Hunyuan3D and TRELLIS GPU adapters (connecting them via `reconstructEndpoint` or native workers) after reviewing model licenses, weights, disk use and dependencies. Keep optional Rodin, Tripo, Meshy or RunPod workers disabled unless approved.
- Implement originals by hash (expanding the existing `outputs/uploads/` archive), non-destructive edits, turnaround edits, clip extraction, separated prop layers, pivot/branch history and durable approval records. Test rejected and stale approvals never launch jobs.

</details>

<br>

---

## Phase 3: refinement

💤 Later. Scored multi-view iterations.

<details open><summary><b>Phase 3 steps</b></summary>

Render an eight-view contact sheet. Compare silhouettes, landmark proportions, normals and materials against approved references. Record critique, proposed delta and score for each attempt. Cap iterations, reject regressions and keep the best checkpoint. Test cancellation and recovery.

</details>
