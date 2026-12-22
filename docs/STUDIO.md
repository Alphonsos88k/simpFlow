# Studio charter

Read this with [AGENTS.md](../AGENTS.md) and [PLAN.md](PLAN.md) at the start of each thread. These are durable project instructions. Record changes here so the next session can pick up the work.

## Direction

simpFlow is a local-first Blender character and scenic rendering studio. Start with one stylized illustration. The first machine has an RTX 4080 with 16 GB of VRAM. **Local inference only** is the user's current choice. RunPod is a possible future private worker. Obtain a new decision before using it, uploading anything, purchasing access or committing to a model. Support personal non-commercial remixes with open-weight adapters and retain provenance. Keep the first feasible path short.

## User journey

1. Inspiration collects a primary image, optional influences with strength controls, prompt, style and detail (Medium by default). Support choosing multiple video frames later.
2. Direction keeps edits and complete pivots on separate branches. Show editable front, side and back turnaround images. Mark inferred angles and never require a back photo. Separate bare A-pose and accessories in 2D. Obtain approval of the exact revision before reconstruction. Any revision of the inputs invalidates the prior approval for the new branch.
3. Studio loads the approved base and separate parts. Re-snap camera, lighting, style and equipment independently. Preserve originals, dense meshes, approved revisions, generated maps and portable scene recipes. Every stage should be reachable through branch history without silently overwriting another branch.

## Design and engineering

Keep the main studio calm and readable. Prefer Tokyo Night and Monokai colors, bold filled buttons, restrained deco geometry and vector icons. Avoid glow and ornamental clutter. Keep the HUD distinct, charming and compact. Design low-resolution Japanese-inspired animal mascots with walk cycles, desk poses, tiny accessories, visible job titles and task-based dialogue. Pip is a Bernese mountain dog, Koda a Highland cow and Prism a parrot. The cast draws from 33 original species: Bernese mountain dog, barn owl, red panda, lop-eared bunny, raccoon, fox, badger, ferret, parrot, otter, Highland cow, hedgehog, Shiba Inu, cat, squirrel, mouse, duck, tortoise, pug, frog, capybara, penguin, axolotl, koala, sloth, alpaca, hamster, platypus, Siberian husky, Alaskan malamute, bulldog, bull and bear. Preserve the 20 IDs in [the roster](../.studio/agents.json).

Prefer legible code. Document functions at their headers, comment non-obvious constraints, and separate host services from embedded Blender code. Python and dependency-free browser code suffice for Phase 0. Evaluate React when the branch editor needs it. Measure runtime and VRAM before choosing model deployment.

