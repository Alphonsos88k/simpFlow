# Roadmap and handoff

Read [STUDIO.md](STUDIO.md) first. Update this file when a checkpoint changes.

## Status

The standalone distribution excludes the local `studio_hud/` extension. Its historical checkpoints below apply only to workspaces with that extension installed.

| Phase | Status | Next step |
| --- | --- | --- |
| [Phase 0: local proof and upgrade waves](#phase-0-local-proof-and-upgrade-waves) | ✅ Done, two items open | Phase 3 MCP director loop and Phase 1 polish |
| [Checkpoint 2026-12-20](#checkpoint-2026-12-20) | ✅ HUD checks pass | Re-run the main suite, then a judge pass on the split HUD |
| [Checkpoint 2026-12-20 afternoon](#checkpoint-2026-12-20-afternoon) | ✅ HUD waves landed | Finish fridge-first meals and long picnic tables |
| [Night shift](#night-shift) | Implemented | Verify shift handoffs with the HUD tests |
| [Phase 1: make the Blender path reusable](#phase-1-make-the-blender-path-reusable) | ⏳ Planned | Harden `optimize_generic()` |
| [Phase 2: web studio and adapters](#phase-2-web-studio-and-adapters) | ⏳ Planned | First local GPU model benchmark |
| [Phase 3: refinement](#phase-3-refinement) | 💤 Later | Eight-view contact sheet and scored iterations |

<br>

---

## Phase 0: local proof and upgrade waves

✅ Done, except the Phase 3 MCP director loop and the Phase 1 polish items.

<details open><summary><b>Phase 0 checklist</b></summary>

- [x] Workspace initialized with 20 persistent roles, private lead and architect offices, front-facing workstations, randomized cast, recent work and a two-minute transition from done to idle.
- [x] Pixel Office lunch update. Vertical café and WC, two café tables, two lounge sofas, a menu of 30 pixel lunches, desk meals, phone checks and animated drinks. Lunch lasts at most 15 seconds including travel. Only overdue chats can summon the manager. Incoming assignments cancel breaks on the next HUD update. Verified with the live office, `node studio_hud/tests/hud_breaks.cjs` and 45 Python tests.
- [x] Pixel Office rooms & life update (2026-12-18).
  - **Rooms:** glass partitions with doors (every room trip walks corridor → doorway → seat). Café four-seat tables and lounge facing sofa pairs, half of all seats facing north with back-view sprites. A TV per sofa pair, bookcases, and a noticeboard and clock instead of the lounge window.
  - **Scale:** furniture and people stay at the desk scale; rooms grow, never shrink art.
  - **Behaviour:** workers walk litter to the right corner bin (trash, paper, metal & plastic) and gather in standing huddles in rooms and aisles. Hallway bins moved beside the cubicles.
  - **Sky and TV:** a 24-minute day/night sky with six weather states, and 15 TV channels surfed independently per screen with a channel guide.
  - **Cast:** leadership species are random (lead and architect differ).
  - Checks: `node studio_hud/tests/hud_*.cjs`, **62/62** Python tests (`test_cast.py`, `test_palette.py`, `test_proof.py`, `test_studio.py`).
- [x] Hidden debug flag and MCP gate. Normal mode needs Blender MCP to render (409 `mcp_required`, an "Open Blender" card in Step 3). Debug mode (`SIMPFLOW_DEBUG`, `.studio/settings.json` `debug`, `--debug`) keeps headless renders and is invisible in the UI (`body.dataset.debug` removed). Finished scenes open in live Blender (`liveSync`).
- [x] Thirteen new mascots (Capybara, Penguin, Axolotl, Koala, Sloth, Alpaca, Hamster, Platypus, Siberian Husky, Alaskan Malamute, Bulldog, Bull, Bear) drawn in `studio_hud/web/art.js` and promoted into `ART_SPECIES` (`PENDING_ART_SPECIES = ()`, **33/33** castable species verified by `test_all_33_species_are_castable`).
- [ ] Phase 3 MCP director loop: an LLM reads multi-angle renders and adjusts materials, lighting and pose through Blender MCP. This is what will loosen the stiff template look; MCP alone is only the transport.
- [x] Headless Blender 3.0.0 procedural SVG courier with 6 built-in JSON style templates (`courier`, `pixar_sss`, `synthwave`, `realism`, `cel_anime`, `flat_2d`), Cycles (CPU / CUDA / OptiX with GPU→CPU retry fallback) and EEVEE routing, `Low` (1K) / `Medium` (2K) / `High` (4K) optimization and 4-pass Cycles texture transfer preserving immutable `dense.blend`, 4 cap sockets (`head_top`, `neck` `z=-.08`, `hand_L`, `hand_R`), 3 non-destructive poses (`neutral`, `cheer`, `action`), width/height proportion scaling, and Blender 3.x/4.x/5.x compatibility helpers.
- [x] Kickoff proof baseline verified (`python scripts/proof.py`: `55,696` dense bare triangles, `33,264` optimized bare `20261218-133220-d2846f`, `41,748` equipped reused `20261218-133303-6f9371`).
- [x] Three-step web studio (editable palette hex, proportions, `{name, weight}` influence metadata persisted in `recipe.json`, `0.05`-step camera scale/exposure), 4-tab Settings modal (`General`, `Blender`, `Blender MCP`, `3D Models`), detached Blender launcher (`src/blender/startup.py`, `POST /api/blender/launch`), live Blender MCP client (`lib/mcp_client.py` TCP addon socket + stdio JSON-RPC `tools/list` + `Send to live Blender (MCP)`), selective `409` concurrency gate, Windows atomic I/O hardening, strict `read_json` retry errors, and daemon lifecycle CLI (`serve`, `hud`, `restart`, `stop`, `kickoff`, `status`, `doctor`, `render`).
- [x] Local volumetric relief sculpting (`lib/reconstruct.py`, upright OBJ import `axis_forward="Y", axis_up="Z"`, verified `20261218-133147-7c0667` on dark olive claymation), `.glb`/`.gltf`/`.obj` mesh import (`dataBase64`/`dataUrl`, 48 MB), optional HTTP `reconstructEndpoint` client, and custom natural-language 3D style compiler (`lib/style_compiler.py`, `olive` token, live `SSS` + 5-swatch preview, atomic save returning `saved.id`).
- [x] Final Wave 3 QA & independent Judge pass (`pid 23568`, fingerprint `92d79f97fbad`): **62/62** Python unit tests, **14/14** JS `node --check`, **3/3** Node HUD suites (`hud_breaks.cjs`, `hud_paths.cjs`, `hud_updates.cjs`), real Blender 3.0.0 proof (`20261218-184636-521518` / `20261218-184641-4a9751`), **Waffles: `Pass`**, **Judge Maple: `Pass w/ minor`**, **Judge Biscuit: `Pass w/ minor`**, **Judge Fern: `Pass w/ minor`** (fixed wide-desktop sticky `.viewer`, corridor-edge hallway bins, `!owl.task?.trim()` patrol guard, `lastTvAt` reduced-motion cache, `Menu`/`Channels` `type="button"`, `tidyLegs` guards, and `body.dataset.debug` removal). Prior Wave 2 baseline was 42/42. See [verification](VERIFY.md).
- [x] Semi-automatic setup wizard, bundled MCP add-on & scrollable menus (`pid 19624`, fingerprint `5364436b1df2`):
  - **Bundled MCP add-on:** `src/blender/simpflow_mcp_addon.py` (loopback-only `127.0.0.1:9876`, main-thread `bpy.app.timers` queue, `get_scene_info` / `execute_code`, N-panel, restart/cancellation-safe) + `src/blender/startup.py` (prefers `simpflow_mcp_addon` ahead of third-party copies).
  - **Preflight & launchers:** `lib/setup.py` (separate `.studio/setup.json`, allowlisted `pillow`/`numpy`, OS pkg manager detection, atomic add-on install, zero `debug` leak), `studio.py setup` / `doctor`, and `launch.bat` / `launch.sh` Python 3.10+ + `setup --check` preflight.
  - **First-time splash, full-app MCP gate & scrollable menus:** `<dialog id="setupSplash">` (`src/web/setup.js`, header `Setup •`, Settings → General `Show setup splash on startup` toggle + `Open setup wizard…`) always shows once until dismissed (`Esc`, `×`, **Skip for now**, or **Enter simpFlow →** persists `dismissed: true` permanently until re-enabled in Settings); regular users without MCP connected see the full-app `#appMcpWall` gate blocking Steps 1–3; max-height `overflow-y: auto` `.inspector` configuration boxes with sticky headers/footers across Steps 1–3 on desktop, split-pane, and mobile.
  - **Checks:** **76/76** Python tests (`tests/test_setup.py`), **15/15** JS `node --check`, **3/3** Node HUD suites, `sh -n launch.sh`, Blender 3.0.0 add-on smoke test, and **Waffles: `Pass`**, **Judge Maple: `Pass w/ minor`**, **Judge Biscuit: `Pass w/ minor`**, **Judge Fern: `Pass after fix`** (fixed `res.ok === false` handling, `data-tone` banner styling, `gpu.ollamaAvailable`, instant close, neutral optional GPU LED, amber Card 3 state, polling close guard, `launch.sh` 3.10+ check, `launch.bat` exit-code handling, and add-on thread/cancel hygiene).
- [x] Final Wave 5/6 — GrabCut Isolation, Background Swapper, Rotating Vending, Auto-Palette & Help Tooltips (`pid 19136`, fingerprint `14f4f8e41d1c`):
  - **Subject isolation (`lib/reconstruct.py`, `src/server.py`, `lib/runtime.py`, `src/web/isolate.js`):** OpenCV GrabCut (`cv2` 4.10.0) with multi-zone Lab border seeding, exterior-connected `ext_bg` + salient bbox `GC_PR_FGD` full-body bridging (`test_hero.png`: `26.2%` coverage, all 8 body parts kept, sky/grass removed), interactive Box/Keep/Remove brush editor feeding Step 3 `image_to_3d_obj(..., hints=...)`, honest `method` reporting (`alpha`/`grabcut`/`flood`/`ellipse`), and border-flood fallback.
  - **Swappable Studio Backgrounds (`src/blender/stage.py`, `lib/runtime.py`, `src/server.py`, `src/web/index.html`, `src/web/app.js`, `src/web/style.css`):** `backgroundMode` supporting `studio` (arch), `solid`, `gradient` (+ 6 one-click presets), cover-fit packed `image` (with PNG alpha blended over `bgColor`), and `transparent` alpha; `Is Camera Ray` preserves style GI lighting; `job.rendered` hydrates all 4 background fields on reload; empty Custom-image submit rejected client- and server-side. Proven in headless Blender 3.0.
  - **Creative Direction & Courier cap (`src/web/direction.js`, `src/web/inspiration.js`, `src/web/index.html`, `src/web/app.js`):** Step 2 displays the uploaded image / isolated cutout instead of the Courier penguin with auto-sampled palette and unclipped `CUTOUT PALETTE` chips; Courier cap moved to Step 2 → **Accessories**, off by default for uploaded images and imported meshes.
  - **Rotating vending, wording, recycling & stash (`studio_hud/web/food.js`, `studio_hud/web/vending.js`, `studio_hud/web/vending.css`, `studio_hud/web/breaks.js`, `studio_hud/web/config.js`):** Expanded to 24 snacks + 18 drinks (128/128 unique 24×16 sprites, incl. `Matcha Merge Latte`, `Sakura Commit Fizz`, `Ultra-Byte Zero`, `Mountain Queue Citrus`, `Sparkling Stream Water`, `Peach Pipeline Tea`, `Soft-Reboot Cookies`, `Kernel Crunch Almonds`, `Sour Loop Gummies`, `Pixel Pop Candy`), O(slots) closed-form 2-in-game-day (`2_880_000` ms) rotation swapping `5/16` (31.25%) snacks and `4/12` (33.33%) drinks with cycle-cached `vendingStock`, `NEW`/`LEAVING` tags + Next delivery peek, scroll-free `Snack Overflow`, zero `"Stocking up"` text, `1.75×` vending (`1.25×` total drinks, `1.30×` snacks), laziness-scaled hallway vs café recycling, and `localStorage` stash persistence (`simpflow.hud.stashes.v1`).
  - **Plain-English `?` hover tooltips (`src/web/help.js`, `studio_hud/web/config.js`, `studio_hud/web/hud.css`):** 75 main-app tooltips across Header/Steps 1–3/Settings/Setup + all 18 Employee config rules styled as floating amber-bordered popovers (`#staffHelpBubble`).
  - **Checks:** **106/106** Python tests (0 failures, 0 errors, 0 skipped), **20/20** JS `node --check`, **5/5** Node HUD suites (`hud_breaks.cjs`, `hud_paths.cjs`, `hud_staffing.cjs`, `hud_tv.cjs`, `hud_updates.cjs`), headless Blender 3.0 background & PNG alpha proofs, zero browser console errors on `/` and `/hud/`, **Judge Biscuit: `PASS`**, **Judge Fern: `PASS`**, **Judge Maple: `PASS WITH NOTES`**. See [verification](VERIFY.md).
- [ ] Phase 1 polish & AI adapters: volumetric sculpt rim edge-dilation/smoothing, further `neck` cap forward clearance vs. chest/strap, `optimize_generic()` High subsurf ceiling guard for `24k–29.9k`-quad meshes, `_record_recent()` on `blocked`, Windows retry in `save_custom_style()`, and full back-angle AI / ComfyUI / Hunyuan3D / TRELLIS adapters.

</details>

### Café Menu

✅ Done. One dialog covers the café, fridge and both vending machines.

<details open><summary><b>Café Menu checklist</b></summary>

- [x] One dialog covers 45 lunches, seven coffees, five creamers, eight fridge items and both rotating vending machines. The coffee counter, creamer stand, fridge and two vending machines open their own tabs. Heating appliances and the water dispenser remain scenery for employee breaks.
- [x] Workers order from the coffee list. Black coffee stays plain. Other coffees have a 30% chance of a creamer. The fridge shows shared storage, including personal items, without tracking quantities.
- [x] Checked the menu at 320 and 1280 CSS pixels, arrow-key navigation, Escape, vending pickup and all five HUD suites. The break and path tests cover coffee choices, distinct artwork and separate click targets.
- [x] All six tabs share one responsive width. Hovering the question mark beside a snack name shows one fact about a real-world counterpart. Verified all 24 packages across rotating deliveries. Source links live alongside the facts in [vending-facts.js](../studio_hud/web/vending-facts.js).
- [x] Coffee cups, paper cups, bottles and cans use one nine-frame sip per break. Checked standing, seated and rear poses for the lift, tilt and return. Only solid foods trigger chewing.

</details>

### Checkpoint 2026-12-20

✅ Recent waves: subject isolation, backgrounds, café life, the HUD split and the crunch queue.

<details open><summary><b>Waves of 2026-12-19 and 2026-12-20</b></summary>

- [x] **Main app waves (2026-12-19):** subject isolation with OpenCV GrabCut and the Box/Keep/Remove brush editor; the Step 2 palette sampled from the uploaded image or cutout; the Courier cap moved to Step 2 → **Accessories** (off by default for uploads and meshes); swappable studio backgrounds (`studio`, `solid`, `gradient`, `image`, `transparent`); plain-English `?` help tips. Details and checks are in the Wave 5/6 entry above.
- [x] **Café life (2026-12-19/20):** vending rotation over 50 snacks and 50 drinks (about a third swapped every 2 office days, `NEW`/`LEAVING` tags, real-world facts) inside the shared Café Menu; a cafeteria serving window with a serving line, cook and tray pickup, and combos with sides; a fridge day cycle (5 am delivery plan, packed lunches, manager check after 17:00); lounge events (seven games, one booking at a time, postponed rematches, no new game after 15:00, visiting animal spectators with nothing persisted).
- [x] **HUD split (2026-12-20):** the Pixel Office now lives in its own folder, `studio_hud/` (`web/`, `crew.py`, `office.py`, `dispatch.py`, `__main__.py`, `tests/`), documented in [studio_hud/README.md](../studio_hud/README.md). Shared paths and atomic JSON moved to `lib/storage.py`. `src/server.py` still serves `/hud/`, and `python -m studio_hud` runs the office alone on port 8766.
- [x] **Crunch queue (2026-12-20):** `python studio.py crunch enqueue|claim|list` queues extra temporary roles ("hats") per roster ID and claims them under `--cap` (default and maximum 20, the roster size). `python -m studio_hud.dispatch` plans a whole batch. Each crew entry carries a `dispatched` flag for the **Dispatched** view.
- **Checks (docs pass, 2026-12-20 morning):** 8 Node HUD suites and 24 Python tests in `studio_hud/tests` passed. Superseded by the afternoon checkpoint below.
- [ ] Pending: re-run the main `tests/` suite and give the split HUD a judge pass.

</details>

### Checkpoint 2026-12-20 afternoon

✅ Office Potluck, four new lounge tables and a round of café polish. One open question.

<details open><summary><b>Afternoon wave of 2026-12-20</b></summary>

- [x] **Office Potluck:** `potluck.js` (schedule, plates, line), `potluck-art.js` (trays, buffet and picnic tables), the potluck café layout in `commons.js` and the wiring in `hud.js`. Force it with `?potluck=1` during its lunch window.
- [x] **Lounge games:** scenes 14–17 (poker, mahjong-style tiles, a word board and a five-letter puzzle) painted in `game-scenes.js`. All 25 Lounge Menu games are now bookable via scene variants; a staleness-weighted rotation books every game within about 60 days.
- [x] **Café and office polish:** the sink moved onto the microwave island; Lunch and Dinner menus grouped by cuisine; sweetener packets; vending queues; phone scolds at medium laziness; fun facts on all 100 vending items; a fire extinguisher replaces the hydrant.
- [x] **Main app fix:** the built-in courier's empty `uploadId` is treated as absent instead of rejected (`lib/runtime.py`).
- **Checks (2026-12-20 afternoon):** **18/18** Node HUD suites (`studio_hud/tests/hud_*.cjs`) and **25/25** Python tests in `studio_hud/tests`. The main `tests/` suite was not re-run.
- [x] **Cafeteria window:** redrawn wide and short (12 px opening, 5–7 px tall) with a side-angle hood and sill on the east wall; the line stays on its row. Decided by Pip at the user's request ("make adequate judgments").
- [x] **Evening wave:** iced drinks with an ice stop at the fridge dispenser, stirrers after sweeteners, true pink and blue packets, 35 more books on genre shelves (Fumbler's Guides, politics, philosophy, mystery, classics, romance, trilogies), side-facing bench poses (`benchLeft`/`benchRight`), potluck staples (punch, sodas, charcuterie) always served, fixed-size fridge door bins.
- [ ] **In progress:** two continuous long picnic tables with diners seated along both sides (Clover); fridge-first meals, end-of-day tossing when everyone eats at the café, and the manager's "fridge is too full" text and email (Gizmo, then Dot for the visuals).

</details>

<br>

---

### Night shift

⏭️ The user asked for this to be the **immediate next task** once the current agents are done. Paused on 2026-12-20 evening.

<details open><summary><b>Night shift scope and what already exists</b></summary>

**The ask:** between 15:00 and 18:00 each day-crew member leaves and a night-crew counterpart takes their desk: a different animal and name, managers included. The night crew works until 06:00–08:00, yawns, and leaves. Dispatched agents stay on overtime until their task is done, then pack up and leave at once, so night hours vary. The night crew eats, drinks and snacks as usual, but the café is closed: most ate dinner before arriving, and the rest store food in the fridge and eat it on arrival or near morning, at their desk. The office light runs through morning, afternoon and evening tints, then night, with weather drawn to match.

**Implemented and reviewed**

- Night personas, desk handoffs, overtime, bags, yawns, lighting, overnight meals and the closed café are wired into the HUD.
- The manager's shift card and off-floor patrols follow the same schedule as the visible desk. The daytime manager stays for the fridge check.
- The utensil cabinet stays closed. Both brass handles highlight during pickup. Potluck cards include weekdays and use matching tray artwork.
- Verification covered 24 HUD Node suites and 26 HUD Python tests. Maple, Biscuit and Fern reviewed dispatch, artwork and request alignment. The three-day simulation and night-shift checks run separately.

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
