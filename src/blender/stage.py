"""Parcel post studio. A single turntable root carries camera, lamps and set."""

from math import cos, pi, radians, sin
from pathlib import Path

import bpy
from mathutils import Vector


def _linear(hex_color):
    """Convert a hex sRGB swatch to scene-linear RGB."""
    channels = (v / 255 for v in bytes.fromhex(hex_color.lstrip("#")))
    return tuple(v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
                 for v in channels)


def _finish(name, color):
    """Create a matte surface or metallic trim from the style palette."""
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    shader = mat.node_tree.nodes.get("Principled BSDF")
    mat.diffuse_color = (*_linear(color), 1)
    shader.inputs["Base Color"].default_value = mat.diffuse_color
    shader.inputs["Roughness"].default_value = 0.35 if name == "trim" else 0.7
    shader.inputs["Metallic"].default_value = 0.45 if name == "trim" else 0
    return mat


def _obj(root, name, data, location=(0, 0, 0)):
    """Link a stage object in the turntable's coordinate system."""
    obj = bpy.data.objects.new(name, data)
    root.users_collection[0].objects.link(obj)
    obj.parent = root
    obj.location = location
    return obj


def _mesh(root, name, vertices, faces, finish):
    """Attach a single-material mesh to the turntable."""
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    mesh.materials.append(finish)
    mesh.update()
    return _obj(root, name, mesh)


def _plinth(root, finishes):
    """Build the stepped display base with its top at foot height."""
    sides = 128
    objs = []
    for name, key, radius, bottom, top, bevel in (
        ("Foot", "base", 1.81, -0.31, -0.12, 0.035),
        ("Band", "trim", 1.79, -0.12, -0.085, 0.009),
        ("Porcelain", "stone", 1.78, -0.085, 0, 0.03),
    ):
        points = [(radius * cos(2 * pi * i / sides), radius * sin(2 * pi * i / sides), z)
                  for z in (bottom, top) for i in range(sides)]
        faces = [list(reversed(range(sides))), list(range(sides, 2 * sides))]
        for i in range(sides):
            j = (i + 1) % sides
            faces.append((i, j, j + sides, i + sides))
        ring = _mesh(root, name, points, faces, finishes[key])
        # Smooth all ring polygons so grazing EEVEE rim lights don't show pedestal facets.
        for face in ring.data.polygons:
            face.use_smooth = True
        edge = ring.modifiers.new("Soft edge", "BEVEL")
        edge.width = bevel
        edge.segments = 4
        edge.harden_normals = True
        if hasattr(ring.data, "use_auto_smooth"):
            ring.data.use_auto_smooth = True
        objs.append(ring)
    return objs


def _backdrop(root, finishes):
    """Layer the arch and star motifs in front of a curved studio sweep."""
    objs = []
    profile = [(-10, -0.31)]
    for i in range(25):
        angle = i * pi / 48
        profile.append((3.0 + sin(angle), 0.69 - cos(angle)))
    profile.append((4.0, 10.0))
    sweep = _mesh(root, "Sweep", [(x, y, z) for y, z in profile for x in (-10, 10)],
                  [(i, i+1, i+3, i+2) for i in range(0, len(profile)*2-2, 2)],
                  finishes["sweep"])
    for p in sweep.data.polygons:
        p.use_smooth = True
    objs.append(sweep)
    for depth, width, key in ((3.0, 2.01, "trim"), (2.99, 1.987, "sweep"),
                              (2.98, 1.90, "arch")):
        points = [(width, depth, -0.31)]
        points += [(width*cos(i*pi/96), depth, 1.61 + width*sin(i*pi/96))
                   for i in range(97)]
        points.append((-width, depth, -0.31))
        objs.append(_mesh(root, "Arch", points, [list(range(len(points)))], finishes[key]))
    for x, z, size in [(-2.11, 2.53, 0.14), (-1.96, 2.76, 0.055),
                       (2.09, 2.2, 0.07), (2.22, 2.42, 0.12)]:
        points = [(x + dx*size, 2.97, z + dz*size) for dx, dz in
                  [(0, -1.4), (0.2, -0.24), (1, 0), (0.2, 0.24),
                   (0, 1.4), (-0.2, 0.24), (-1, 0), (-0.2, -0.24)]]
        objs.append(_mesh(root, "Star", points, [list(range(8))], finishes["trim"]))
    return objs


_QUALITY_PRESETS = {
    "draft": {"bounces": 4, "adaptive": None},
    "balanced": {"bounces": 6, "adaptive": 0.02},
    "high": {"bounces": 8, "adaptive": 0.01},
    "ultra": {"bounces": 12, "adaptive": 0.005},
}


def _pick(recipe, key, default):
    """Return an optional recipe override, falling back when missing or None."""
    value = recipe.get(key)
    return default if value is None else value


def _configure_cycles_gpu(scene, backend):
    """Enable CUDA or OptiX GPU devices for Cycles, falling back cleanly to CPU."""
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        prefs.compute_device_type = backend
        prefs.get_devices()
        enabled = False
        for device in prefs.devices:
            if device.type == backend:
                device.use = True
                enabled = True
            elif device.type == "CPU":
                device.use = False
        if enabled:
            scene.cycles.device = "GPU"
            return
    except Exception:
        pass
    scene.cycles.device = "CPU"


def _configure_engine(scene, engine, config, samples, recipe, res_x, res_y):
    """Configure EEVEE or Cycles (CPU/CUDA/OptiX), bounces, adaptive sampling, and denoising."""
    if engine == "eevee":
        engines = {
            item.identifier
            for item in bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items
        }
        scene.render.engine = (
            "BLENDER_EEVEE_NEXT" if "BLENDER_EEVEE_NEXT" in engines else "BLENDER_EEVEE"
        )
        if hasattr(scene.eevee, "taa_render_samples"):
            scene.eevee.taa_render_samples = max(4, min(64, samples))
        return

    scene.render.engine = "CYCLES"
    if engine == "cycles_optix":
        _configure_cycles_gpu(scene, "OPTIX")
    elif engine == "cycles_cuda":
        _configure_cycles_gpu(scene, "CUDA")
    else:
        scene.cycles.device = "CPU"

    if not hasattr(scene, "cycles"):
        return
    quality_preset = str(_pick(recipe, "qualityPreset", "")).lower()
    preset = _QUALITY_PRESETS.get(quality_preset, {})
    max_bounces = max(1, min(16, int(_pick(recipe, "maxBounces", preset.get("bounces", 4)))))
    scene.cycles.samples = samples
    scene.cycles.seed = config["seed"]
    scene.cycles.max_bounces = max_bounces
    for attr in ("diffuse_bounces", "glossy_bounces", "transmission_bounces"):
        if hasattr(scene.cycles, attr):
            setattr(scene.cycles, attr, max_bounces)

    adaptive = _pick(recipe, "adaptiveThreshold", preset.get("adaptive"))
    if adaptive is not None and hasattr(scene.cycles, "use_adaptive_sampling"):
        scene.cycles.use_adaptive_sampling = True
        scene.cycles.adaptive_threshold = max(0.0, float(adaptive))

    denoise = bool(_pick(recipe, "denoise", True))
    scene.cycles.use_denoising = denoise
    if denoise:
        scene.cycles.denoiser = "OPENIMAGEDENOISE"
        if hasattr(scene.cycles, "denoising_input_passes"):
            scene.cycles.denoising_input_passes = "RGB_ALBEDO_NORMAL"
        if hasattr(scene.cycles, "denoising_prefilter"):
            scene.cycles.denoising_prefilter = "ACCURATE"

    if (quality_preset in ("high", "ultra") or max(res_x, res_y) >= 1920) and hasattr(scene.cycles, "filter_width"):
        scene.cycles.filter_width = 1.2


def _find_node(nodes, node_type):
    """Return the first node matching a Blender shader/compositor node type."""
    return next((node for node in nodes if node.type == node_type), None)


def _find_output(nodes):
    """Return the active Material Output node, or the first one available."""
    outputs = [node for node in nodes if node.type == "OUTPUT_MATERIAL"]
    return next((node for node in outputs if node.is_active_output), outputs[0] if outputs else None)


def _character_materials(finishes):
    """Yield (material, bsdf, output) for non-stage node materials."""
    stage_mats = set(finishes.values())
    for mat in bpy.data.materials:
        if mat in stage_mats or getattr(mat, "is_grease_pencil", False):
            continue
        if not mat.use_nodes or mat.node_tree is None:
            continue
        nodes = mat.node_tree.nodes
        yield mat, _find_node(nodes, "BSDF_PRINCIPLED"), _find_output(nodes)


def _subject_meshes(stage_objs):
    """Yield non-stage mesh objects in the scene."""
    for obj in bpy.data.objects:
        if obj.type == "MESH" and obj not in stage_objs:
            yield obj


def _clamp01(value):
    """Clamp a numeric shader parameter to [0.0, 1.0]."""
    return max(0.0, min(1.0, float(value)))


def _set_input(shader, names, value, only_unlinked=False):
    """Set the first matching input socket across Blender 3.x, 4.x, and 5.x."""
    if isinstance(names, str):
        names = (names,)
    for name in names:
        socket = shader.inputs.get(name)
        if socket is not None:
            if not only_unlinked or not socket.is_linked:
                socket.default_value = value
            return socket
    return None


def _color_mix_node(node_tree, blend_type="MULTIPLY"):
    """Create a color mix node compatible with Blender 3.x, 4.x, and 5.x."""
    if hasattr(bpy.types, "ShaderNodeMix"):
        node = node_tree.nodes.new("ShaderNodeMix")
        node.data_type = "RGBA"
        node.blend_type = blend_type
        # RGBA sockets share names with float/vector sockets on ShaderNodeMix.
        return node.inputs[0], node.inputs[6], node.inputs[7], node.outputs[2]
    node = node_tree.nodes.new("ShaderNodeMixRGB")
    node.blend_type = blend_type
    return node.inputs["Fac"], node.inputs["Color1"], node.inputs["Color2"], node.outputs["Color"]


def _feed_color(node_tree, source_input, target_input):
    """Forward a socket link or default color value from source_input to target_input."""
    if source_input.is_linked:
        node_tree.links.new(source_input.links[0].from_socket, target_input)
    else:
        target_input.default_value = tuple(source_input.default_value)


def _match_subsurface_color(node_tree, bsdf):
    """Copy Base Color into unlinked Subsurface Color so Blender 3.x keeps hues clean."""
    base = bsdf.inputs.get("Base Color")
    sss_color = bsdf.inputs.get("Subsurface Color")
    if base is not None and sss_color is not None and not sss_color.is_linked:
        _feed_color(node_tree, base, sss_color)


def _replace_surface(node_tree, out, from_socket):
    """Replace all Material Output Surface links with from_socket."""
    surface = out.inputs.get("Surface")
    if surface is None:
        return
    for link in list(surface.links):
        node_tree.links.remove(link)
    node_tree.links.new(from_socket, surface)


def _set_normal_bump(node_tree, bsdf, height_socket, strength=0.08, distance=0.01):
    """Attach a procedural bump node ahead of any existing Normal link."""
    normal_in = bsdf.inputs.get("Normal")
    if normal_in is None:
        return
    bump = node_tree.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = strength
    bump.inputs["Distance"].default_value = distance
    node_tree.links.new(height_socket, bump.inputs["Height"])
    if normal_in.is_linked:
        node_tree.links.new(normal_in.links[0].from_socket, bump.inputs["Normal"])
        for link in list(normal_in.links):
            node_tree.links.remove(link)
    node_tree.links.new(bump.outputs["Normal"], normal_in)


def _object_coords(node_tree):
    """Return an Object-space texture coordinate socket for UV-independent grain."""
    return node_tree.nodes.new("ShaderNodeTexCoord").outputs["Object"]


def _set_finish_inputs(finishes, key, roughness=None, clearcoat=None):
    """Tune Principled BSDF roughness/clearcoat on a studio finish material."""
    mat = finishes.get(key)
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return
    bsdf = _find_node(mat.node_tree.nodes, "BSDF_PRINCIPLED")
    if bsdf is None:
        return
    if roughness is not None:
        _set_input(bsdf, ("Roughness",), roughness)
    if clearcoat is not None:
        _set_input(bsdf, ("Coat Weight", "Clearcoat"), clearcoat)


def _set_trim_emissive(finishes, color_hex="#ffc578", strength=2.5):
    """Switch the studio trim material to an emissive neon accent."""
    trim = finishes.get("trim")
    if trim is None or not trim.use_nodes or trim.node_tree is None:
        return
    nt = trim.node_tree
    out = _find_output(nt.nodes)
    if out is None:
        return
    em = nt.nodes.new("ShaderNodeEmission")
    em.inputs["Color"].default_value = (*_linear(color_hex), 1.0)
    em.inputs["Strength"].default_value = strength
    _replace_surface(nt, out, em.outputs["Emission"])


def _append_compositor_node(scene, bl_idname):
    """Chain a compositor node right before Composite without clobbering prior nodes."""
    scene.use_nodes = True
    nt = scene.node_tree
    rl = _find_node(nt.nodes, "R_LAYERS") or nt.nodes.new("CompositorNodeRLayers")
    comp = _find_node(nt.nodes, "COMPOSITE") or nt.nodes.new("CompositorNodeComposite")
    comp_in = comp.inputs["Image"]
    if comp_in.is_linked:
        upstream = comp_in.links[0].from_socket
        for link in list(comp_in.links):
            nt.links.remove(link)
    else:
        upstream = rl.outputs["Image"]
    node = nt.nodes.new(bl_idname)
    node_in = node.inputs.get("Image") or node.inputs[0]
    node_out = node.outputs.get("Image") or node.outputs[0]
    nt.links.new(upstream, node_in)
    nt.links.new(node_out, comp_in)
    return node


def _apply_compositor_bloom(scene, threshold=0.8, mix=-0.35):
    """Append Fog Glow compositor bloom onto the active scene compositor."""
    glare = _append_compositor_node(scene, "CompositorNodeGlare")
    glare.glare_type = "FOG_GLOW"
    glare.quality = "HIGH"
    glare.threshold = threshold
    glare.mix = max(-1.0, min(1.0, mix))


def _enable_freestyle(scene, thickness):
    """Enable Freestyle outlines and ensure empty-scene linesets have a linestyle."""
    scene.render.use_freestyle = True
    scene.render.line_thickness = thickness
    for layer in scene.view_layers:
        fs = layer.freestyle_settings
        if not fs.linesets:
            fs.linesets.new("LineSet")
        for lineset in fs.linesets:
            if lineset.linestyle is None:
                lineset.linestyle = bpy.data.linestyles.new("LineStyle")


def _apply_cel_ramp(scene, shading, finishes, stops, cycles_look, default_outline):
    """Apply EEVEE ShaderToRGB quantization or Cycles high-contrast Freestyle."""
    if scene.render.engine.startswith("BLENDER_EEVEE"):
        for mat, bsdf, out in _character_materials(finishes):
            if bsdf is None or out is None:
                continue
            nt = mat.node_tree
            s2r = nt.nodes.new("ShaderNodeShaderToRGB")
            ramp = nt.nodes.new("ShaderNodeValToRGB")
            ramp.color_ramp.interpolation = "LINEAR"
            while len(ramp.color_ramp.elements) < len(stops):
                ramp.color_ramp.elements.new(0.5)
            for idx, (pos, color) in enumerate(stops):
                ramp.color_ramp.elements[idx].position = pos
                ramp.color_ramp.elements[idx].color = color
            base = bsdf.inputs.get("Base Color")
            nt.links.new(bsdf.outputs["BSDF"], s2r.inputs["Shader"])
            nt.links.new(s2r.outputs["Color"], ramp.inputs["Fac"])
            if base is not None:
                # Isolate lighting intensity in ShaderToRGB, then multiply back Base Color.
                fac_in, color1_in, color2_in, result_out = _color_mix_node(nt, "MULTIPLY")
                fac_in.default_value = 1.0
                _feed_color(nt, base, color1_in)
                for link in list(base.links):
                    nt.links.remove(link)
                base.default_value = (1.0, 1.0, 1.0, 1.0)
                _set_input(bsdf, ("Specular IOR Level", "Specular"), 0.05, only_unlinked=True)
                em = nt.nodes.new("ShaderNodeEmission")
                em.inputs["Strength"].default_value = 1.0
                nt.links.new(ramp.outputs["Color"], color2_in)
                nt.links.new(result_out, em.inputs["Color"])
                _replace_surface(nt, out, em.outputs["Emission"])
            else:
                _replace_surface(nt, out, ramp.outputs["Color"])
    else:
        scene.view_settings.look = cycles_look

    outline = float(shading.get("outline", default_outline))
    if outline <= 0:
        scene.render.use_freestyle = False
    else:
        _enable_freestyle(scene, max(0.5, outline * 100.0))


def _shade_sss(_scene, shading, finishes, _trim_hex, _stage_objs):
    """Enable subtle subsurface scattering and softer roughness on character materials."""
    subsurface = float(shading.get("subsurface", 0.08))
    for mat, bsdf, _ in _character_materials(finishes):
        if bsdf is None:
            continue
        _set_input(bsdf, ("Subsurface Weight", "Subsurface"), subsurface)
        _match_subsurface_color(mat.node_tree, bsdf)
        rough = bsdf.inputs.get("Roughness")
        if rough is not None and not rough.is_linked:
            rough.default_value = min(rough.default_value, 0.55)


def _shade_synthwave(scene, shading, finishes, trim_hex, _stage_objs):
    """Make stage trim emissive and wire Fog Glow compositor bloom."""
    _set_trim_emissive(finishes, trim_hex, 2.5)
    bloom = float(shading.get("bloom", 0.35))
    if bloom > 0:
        _apply_compositor_bloom(scene, threshold=0.8, mix=-bloom)


def _shade_realism(_scene, _shading, finishes, _trim_hex, _stage_objs):
    """Add subtle clearcoat on character materials and polish the gallery floor."""
    for _, bsdf, _ in _character_materials(finishes):
        if bsdf is not None:
            _set_input(bsdf, ("Coat Weight", "Clearcoat"), 0.15)
    _set_finish_inputs(finishes, "stone", roughness=0.25)
    _set_finish_inputs(finishes, "sweep", roughness=0.45)


def _shade_cel(scene, shading, finishes, _trim_hex, _stage_objs):
    """Apply crisp 2-stop EEVEE toon shading or Cycles high-contrast Freestyle."""
    stops = (
        (0.36, (0.45, 0.48, 0.62, 1.0)),
        (0.40, (1.0, 1.0, 1.0, 1.0)),
    )
    _apply_cel_ramp(scene, shading, finishes, stops, "High Contrast", 0.015)


def _shade_flat(scene, _shading, finishes, _trim_hex, _stage_objs):
    """Switch character materials to unlit emission under Standard color management."""
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    for mat, bsdf, out in _character_materials(finishes):
        if bsdf is None or out is None:
            continue
        base = bsdf.inputs.get("Base Color")
        if base is None:
            continue
        nt = mat.node_tree
        em = nt.nodes.new("ShaderNodeEmission")
        em.inputs["Strength"].default_value = 1.0
        _feed_color(nt, base, em.inputs["Color"])
        _replace_surface(nt, out, em.outputs["Emission"])


def _shade_clay(_scene, shading, finishes, _trim_hex, _stage_objs):
    """Add gentle SSS and fine noise micro-bump while preserving Base Color textures."""
    subsurface = float(shading.get("subsurface", 0.12))
    for mat, bsdf, _ in _character_materials(finishes):
        if bsdf is None:
            continue
        nt = mat.node_tree
        _set_input(bsdf, ("Subsurface Weight", "Subsurface"), subsurface)
        _match_subsurface_color(nt, bsdf)
        _set_input(bsdf, ("Roughness",), 0.72, only_unlinked=True)
        noise = nt.nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = 28.0
        noise.inputs["Detail"].default_value = 6.0
        noise.inputs["Roughness"].default_value = 0.65
        nt.links.new(_object_coords(nt), noise.inputs["Vector"])
        _set_normal_bump(nt, bsdf, noise.outputs["Fac"], strength=0.08, distance=0.012)


def _shade_ceramic(_scene, shading, finishes, _trim_hex, _stage_objs):
    """Apply glazed vinyl/porcelain coat and sheen while preserving Base Color textures."""
    roughness = float(shading.get("roughness", 0.14))
    clearcoat = float(shading.get("clearcoat", 0.85))
    subsurface = float(shading.get("subsurface", 0.06))
    for mat, bsdf, _ in _character_materials(finishes):
        if bsdf is None:
            continue
        _set_input(bsdf, ("Roughness",), roughness, only_unlinked=True)
        _set_input(bsdf, ("Coat Weight", "Clearcoat"), clearcoat, only_unlinked=True)
        _set_input(bsdf, ("Coat Roughness", "Clearcoat Roughness"), 0.06, only_unlinked=True)
        _set_input(bsdf, ("Subsurface Weight", "Subsurface"), subsurface)
        _match_subsurface_color(mat.node_tree, bsdf)


def _shade_maquette(_scene, shading, finishes, _trim_hex, _stage_objs):
    """Replace character surfaces with neutral sculptor clay."""
    color_hex = shading.get("color", "#b8b0a6")
    roughness = float(shading.get("roughness", 0.58))
    for mat, _bsdf, out in _character_materials(finishes):
        if out is None:
            continue
        nt = mat.node_tree
        clay = nt.nodes.new("ShaderNodeBsdfPrincipled")
        clay.inputs["Base Color"].default_value = (*_linear(color_hex), 1.0)
        _set_input(clay, ("Metallic",), 0.0)
        _set_input(clay, ("Roughness",), roughness)
        _set_input(clay, ("Specular IOR Level", "Specular"), 0.35)
        noise = nt.nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = 36.0
        noise.inputs["Detail"].default_value = 5.0
        nt.links.new(_object_coords(nt), noise.inputs["Vector"])
        _set_normal_bump(nt, clay, noise.outputs["Fac"], strength=0.04, distance=0.008)
        _replace_surface(nt, out, clay.outputs["BSDF"])


def _shade_wood(_scene, _shading, finishes, _trim_hex, _stage_objs):
    """Blend gentle procedural wave wood grain over preserved Base Color textures."""
    for mat, bsdf, _ in _character_materials(finishes):
        if bsdf is None:
            continue
        nt = mat.node_tree
        wave = nt.nodes.new("ShaderNodeTexWave")
        wave.wave_type = "BANDS"
        wave.bands_direction = "Z"
        wave.inputs["Scale"].default_value = 6.5
        wave.inputs["Distortion"].default_value = 4.5
        wave.inputs["Detail"].default_value = 4.0
        nt.links.new(_object_coords(nt), wave.inputs["Vector"])

        grain_ramp = nt.nodes.new("ShaderNodeValToRGB")
        grain_ramp.color_ramp.elements[0].position = 0.15
        grain_ramp.color_ramp.elements[0].color = (0.76, 0.65, 0.52, 1.0)
        grain_ramp.color_ramp.elements[1].position = 0.85
        grain_ramp.color_ramp.elements[1].color = (1.0, 0.96, 0.90, 1.0)
        nt.links.new(wave.outputs["Fac"], grain_ramp.inputs["Fac"])

        base = bsdf.inputs.get("Base Color")
        if base is not None:
            fac_in, color1_in, color2_in, result_out = _color_mix_node(nt, "MULTIPLY")
            fac_in.default_value = 0.22
            _feed_color(nt, base, color1_in)
            nt.links.new(grain_ramp.outputs["Color"], color2_in)
            for link in list(base.links):
                nt.links.remove(link)
            nt.links.new(result_out, base)

        rough = bsdf.inputs.get("Roughness")
        if rough is not None and not rough.is_linked:
            rough_ramp = nt.nodes.new("ShaderNodeValToRGB")
            rough_ramp.color_ramp.elements[0].position = 0.0
            rough_ramp.color_ramp.elements[0].color = (0.44, 0.44, 0.44, 1.0)
            rough_ramp.color_ramp.elements[1].position = 1.0
            rough_ramp.color_ramp.elements[1].color = (0.64, 0.64, 0.64, 1.0)
            nt.links.new(wave.outputs["Fac"], rough_ramp.inputs["Fac"])
            nt.links.new(rough_ramp.outputs["Color"], rough)

        _set_normal_bump(nt, bsdf, wave.outputs["Fac"], strength=0.09, distance=0.01)


def _shade_metallic_statue(_scene, shading, finishes, _trim_hex, _stage_objs):
    """Replace character surfaces with patinated cast bronze."""
    metallic = float(shading.get("metallic", 0.92))
    roughness = float(shading.get("roughness", 0.28))
    lo_r = max(0.14, roughness - 0.06)
    hi_r = min(0.72, roughness + 0.30)
    for mat, _bsdf, out in _character_materials(finishes):
        if out is None:
            continue
        nt = mat.node_tree
        metal = nt.nodes.new("ShaderNodeBsdfPrincipled")
        _set_input(metal, ("Metallic",), metallic)
        noise = nt.nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = 7.5
        noise.inputs["Detail"].default_value = 8.0
        noise.inputs["Roughness"].default_value = 0.65
        nt.links.new(_object_coords(nt), noise.inputs["Vector"])

        patina = nt.nodes.new("ShaderNodeValToRGB")
        patina.color_ramp.elements[0].position = 0.34
        patina.color_ramp.elements[0].color = (*_linear("#3e5449"), 1.0)
        patina.color_ramp.elements[1].position = 0.66
        patina.color_ramp.elements[1].color = (*_linear("#a67642"), 1.0)
        nt.links.new(noise.outputs["Fac"], patina.inputs["Fac"])
        nt.links.new(patina.outputs["Color"], metal.inputs["Base Color"])

        rough_ramp = nt.nodes.new("ShaderNodeValToRGB")
        rough_ramp.color_ramp.elements[0].position = 0.32
        rough_ramp.color_ramp.elements[0].color = (hi_r, hi_r, hi_r, 1.0)
        rough_ramp.color_ramp.elements[1].position = 0.68
        rough_ramp.color_ramp.elements[1].color = (lo_r, lo_r, lo_r, 1.0)
        nt.links.new(noise.outputs["Fac"], rough_ramp.inputs["Fac"])
        nt.links.new(rough_ramp.outputs["Color"], metal.inputs["Roughness"])

        _set_normal_bump(nt, metal, noise.outputs["Fac"], strength=0.06, distance=0.008)
        _replace_surface(nt, out, metal.outputs["BSDF"])


def _shade_marble(_scene, shading, finishes, _trim_hex, _stage_objs):
    """Replace character surfaces with veined Carrara marble."""
    roughness = float(shading.get("roughness", 0.18))
    clearcoat = float(shading.get("clearcoat", 0.45))
    for mat, _bsdf, out in _character_materials(finishes):
        if out is None:
            continue
        nt = mat.node_tree
        marble = nt.nodes.new("ShaderNodeBsdfPrincipled")
        wave = nt.nodes.new("ShaderNodeTexWave")
        wave.wave_type = "BANDS"
        wave.bands_direction = "DIAGONAL"
        wave.inputs["Scale"].default_value = 3.2
        wave.inputs["Distortion"].default_value = 8.5
        wave.inputs["Detail"].default_value = 6.0
        wave.inputs["Detail Roughness"].default_value = 0.6
        nt.links.new(_object_coords(nt), wave.inputs["Vector"])

        veins = nt.nodes.new("ShaderNodeValToRGB")
        veins.color_ramp.elements.new(0.22)
        veins.color_ramp.elements[0].position = 0.08
        veins.color_ramp.elements[0].color = (*_linear("#5c6070"), 1.0)
        veins.color_ramp.elements[1].position = 0.22
        veins.color_ramp.elements[1].color = (*_linear("#b8b3c2"), 1.0)
        veins.color_ramp.elements[2].position = 0.44
        veins.color_ramp.elements[2].color = (*_linear("#f2eef0"), 1.0)
        nt.links.new(wave.outputs["Fac"], veins.inputs["Fac"])
        nt.links.new(veins.outputs["Color"], marble.inputs["Base Color"])

        _set_input(marble, ("Roughness",), roughness)
        _set_input(marble, ("Coat Weight", "Clearcoat"), clearcoat)
        _set_input(marble, ("Subsurface Weight", "Subsurface"), 0.06)
        _match_subsurface_color(nt, marble)
        _set_normal_bump(nt, marble, wave.outputs["Fac"], strength=0.03, distance=0.005)
        _replace_surface(nt, out, marble.outputs["BSDF"])


def _shade_comic(scene, shading, finishes, _trim_hex, _stage_objs):
    """Apply punchy tri-tone comic shading with bold ink Freestyle outlines."""
    stops = (
        (0.26, (0.28, 0.25, 0.46, 1.0)),
        (0.50, (0.72, 0.72, 0.80, 1.0)),
        (0.76, (1.0, 1.0, 1.0, 1.0)),
    )
    _apply_cel_ramp(scene, shading, finishes, stops, "Very High Contrast", 0.028)


def _shade_storybook(scene, shading, finishes, _trim_hex, _stage_objs):
    """Apply soft watercolor sheen and thin Freestyle ink while preserving Base Color."""
    for mat, bsdf, _ in _character_materials(finishes):
        if bsdf is None:
            continue
        _set_input(bsdf, ("Specular IOR Level", "Specular"), 0.12, only_unlinked=True)
        _set_input(bsdf, ("Roughness",), 0.76, only_unlinked=True)
        _set_input(bsdf, ("Sheen Weight", "Sheen"), 0.35, only_unlinked=True)
        _set_input(bsdf, ("Subsurface Weight", "Subsurface"), 0.05)
        _match_subsurface_color(mat.node_tree, bsdf)

    outline = float(shading.get("outline", 0.008))
    if outline <= 0:
        scene.render.use_freestyle = False
    else:
        _enable_freestyle(scene, max(0.5, outline * 100.0))


def _shade_pastel(_scene, shading, finishes, _trim_hex, _stage_objs):
    """Apply plush velvety sheen and soft SSS while preserving Base Color textures."""
    sheen = float(shading.get("sheen", 0.75))
    subsurface = float(shading.get("subsurface", 0.14))
    for mat, bsdf, _ in _character_materials(finishes):
        if bsdf is None:
            continue
        _set_input(bsdf, ("Sheen Weight", "Sheen"), sheen, only_unlinked=True)
        _set_input(bsdf, ("Subsurface Weight", "Subsurface"), subsurface)
        _match_subsurface_color(mat.node_tree, bsdf)
        _set_input(bsdf, ("Roughness",), 0.62, only_unlinked=True)
        _set_input(bsdf, ("Specular IOR Level", "Specular"), 0.22, only_unlinked=True)


def _shade_retro(_scene, _shading, _finishes, _trim_hex, stage_objs):
    """Switch subject mesh polygons to flat shading for a crisp low-poly look."""
    for obj in _subject_meshes(stage_objs):
        for face in obj.data.polygons:
            face.use_smooth = False


def _shade_noir_neon(scene, shading, finishes, trim_hex, _stage_objs):
    """Polish wet dark slate plinth, coat subject, light cyan trim, and add bloom."""
    _set_finish_inputs(finishes, "stone", roughness=0.12, clearcoat=0.85)
    _set_finish_inputs(finishes, "sweep", roughness=0.30, clearcoat=0.25)
    for _, bsdf, _ in _character_materials(finishes):
        if bsdf is not None:
            _set_input(bsdf, ("Coat Weight", "Clearcoat"), 0.35, only_unlinked=True)
    _set_trim_emissive(finishes, trim_hex, 2.8)
    bloom = float(shading.get("bloom", 0.35))
    if bloom > 0:
        _apply_compositor_bloom(scene, threshold=0.75, mix=-bloom)


def _shade_monochrome(scene, _shading, _finishes, _trim_hex, _stage_objs):
    """Convert the render to high-contrast black-and-white via the compositor."""
    scene.view_settings.look = "High Contrast"
    _append_compositor_node(scene, "CompositorNodeRGBToBW")


def _shade_hologram(scene, shading, finishes, trim_hex, _stage_objs):
    """Replace character surfaces with Fresnel edge-glow cyan emission and scanlines."""
    for mat, _bsdf, out in _character_materials(finishes):
        if out is None:
            continue
        nt = mat.node_tree
        lw = nt.nodes.new("ShaderNodeLayerWeight")
        lw.inputs["Blend"].default_value = 0.38
        edge_ramp = nt.nodes.new("ShaderNodeValToRGB")
        edge_ramp.color_ramp.elements[0].position = 0.1
        edge_ramp.color_ramp.elements[0].color = (0.20, 0.20, 0.20, 1.0)
        edge_ramp.color_ramp.elements[1].position = 0.85
        edge_ramp.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
        nt.links.new(lw.outputs["Fresnel"], edge_ramp.inputs["Fac"])

        sep = nt.nodes.new("ShaderNodeSeparateXYZ")
        nt.links.new(_object_coords(nt), sep.inputs["Vector"])
        freq = nt.nodes.new("ShaderNodeMath")
        freq.operation = "MULTIPLY"
        freq.inputs[1].default_value = 42.0
        nt.links.new(sep.outputs["Z"], freq.inputs[0])
        wave = nt.nodes.new("ShaderNodeMath")
        wave.operation = "SINE"
        nt.links.new(freq.outputs["Value"], wave.inputs[0])
        scan_ramp = nt.nodes.new("ShaderNodeValToRGB")
        scan_ramp.color_ramp.elements[0].position = 0.0
        scan_ramp.color_ramp.elements[0].color = (0.55, 0.55, 0.55, 1.0)
        scan_ramp.color_ramp.elements[1].position = 1.0
        scan_ramp.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
        nt.links.new(wave.outputs["Value"], scan_ramp.inputs["Fac"])

        mult = nt.nodes.new("ShaderNodeMath")
        mult.operation = "MULTIPLY"
        nt.links.new(edge_ramp.outputs["Color"], mult.inputs[0])
        nt.links.new(scan_ramp.outputs["Color"], mult.inputs[1])
        boost = nt.nodes.new("ShaderNodeMath")
        boost.operation = "MULTIPLY"
        boost.inputs[1].default_value = 3.2
        nt.links.new(mult.outputs["Value"], boost.inputs[0])

        em = nt.nodes.new("ShaderNodeEmission")
        em.inputs["Color"].default_value = (*_linear("#3cf0ff"), 1.0)
        nt.links.new(boost.outputs["Value"], em.inputs["Strength"])
        _replace_surface(nt, out, em.outputs["Emission"])

    _set_trim_emissive(finishes, trim_hex, 2.4)
    bloom = float(shading.get("bloom", 0.42))
    if bloom > 0:
        _apply_compositor_bloom(scene, threshold=0.7, mix=-bloom)


def _shade_cinematic(_scene, _shading, finishes, _trim_hex, _stage_objs):
    """Apply subtle clearcoat and warm skin softness while preserving Base Color."""
    for mat, bsdf, _ in _character_materials(finishes):
        if bsdf is None:
            continue
        _set_input(bsdf, ("Coat Weight", "Clearcoat"), 0.25, only_unlinked=True)
        _set_input(bsdf, ("Subsurface Weight", "Subsurface"), 0.04)
        _match_subsurface_color(mat.node_tree, bsdf)
        rough = bsdf.inputs.get("Roughness")
        if rough is not None and not rough.is_linked:
            rough.default_value = min(rough.default_value, 0.52)
    _set_finish_inputs(finishes, "stone", roughness=0.35)


def _apply_custom_overrides(scene, mode, shading, finishes, trim_hex):
    """Apply explicit custom shading parameters without breaking Base Color texture links."""
    scalar_map = (
        ("roughness", ("Roughness",), True),
        ("metallic", ("Metallic",), True),
        ("subsurface", ("Subsurface Weight", "Subsurface"), False),
        ("clearcoat", ("Coat Weight", "Clearcoat"), True),
        ("sheen", ("Sheen Weight", "Sheen"), True),
    )
    active = [(names, _clamp01(shading[key]), only_unlinked)
              for key, names, only_unlinked in scalar_map
              if shading.get(key) is not None]
    if active and mode not in ("maquette", "metallic_statue", "marble", "hologram"):
        for mat, bsdf, _ in _character_materials(finishes):
            if bsdf is None:
                continue
            for names, val, only_unlinked in active:
                _set_input(bsdf, names, val, only_unlinked=only_unlinked)
            if shading.get("subsurface") is not None:
                _match_subsurface_color(mat.node_tree, bsdf)

    if mode not in ("synthwave", "noir_neon", "hologram"):
        if shading.get("trimEmissive"):
            _set_trim_emissive(finishes, trim_hex, 2.5)
        bloom = shading.get("bloom")
        if bloom is not None and float(bloom) > 0:
            _apply_compositor_bloom(scene, threshold=0.8, mix=-float(bloom))


_SHADING_MODES = {
    "sss": _shade_sss,
    "synthwave": _shade_synthwave,
    "realism": _shade_realism,
    "cel": _shade_cel,
    "flat": _shade_flat,
    "clay": _shade_clay,
    "ceramic": _shade_ceramic,
    "maquette": _shade_maquette,
    "wood": _shade_wood,
    "metallic_statue": _shade_metallic_statue,
    "marble": _shade_marble,
    "comic": _shade_comic,
    "storybook": _shade_storybook,
    "pastel": _shade_pastel,
    "retro": _shade_retro,
    "noir_neon": _shade_noir_neon,
    "monochrome": _shade_monochrome,
    "hologram": _shade_hologram,
    "cinematic": _shade_cinematic,
}


def _apply_shading(scene, style, finishes, stage_objs):
    """Dispatch non-destructive look-dev shading and optional custom overrides."""
    shading = style.get("shading", {})
    mode = shading.get("mode", "standard")
    trim_hex = style.get("set", {}).get("trim", "#ffc578")
    handler = _SHADING_MODES.get(mode)
    if handler is not None:
        handler(scene, shading, finishes, trim_hex, stage_objs)
    _apply_custom_overrides(scene, mode, shading, finishes, trim_hex)
    return mode


def orbit(angle):
    """Turn the existing set around world Z in degrees, positive toward +X."""
    bpy.context.scene.camera.parent.rotation_euler.z = radians(angle)
    bpy.context.view_layer.update()


def _safe_linear_rgba(value, fallback_hex):
    """Parse a #rrggbb swatch to linear RGBA, falling back cleanly if malformed."""
    raw = str(value or "").strip().lstrip("#")
    if len(raw) == 6:
        try:
            return (*_linear(raw), 1.0)
        except ValueError:
            pass
    return (*_linear(fallback_hex), 1.0)


def _configure_world_background(scene, world_linear, bg_mode, recipe, res_x, res_y):
    """Swap camera-visible background while preserving original world light for GI rays.

    Returns the flat-colour sockets the camera sees directly (solid colour, gradient stops,
    image letterbox fill) so setup() can compensate them for the final view transform.
    """
    world = scene.world
    world.use_nodes = True
    nt = world.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputWorld")
    light_path = nt.nodes.new("ShaderNodeLightPath")
    mix_shader = nt.nodes.new("ShaderNodeMixShader")
    gi_bg = nt.nodes.new("ShaderNodeBackground")
    cam_bg = nt.nodes.new("ShaderNodeBackground")

    gi_bg.inputs["Color"].default_value = (*world_linear[:3], 1.0)
    gi_bg.inputs["Strength"].default_value = 1.0
    cam_bg.inputs["Strength"].default_value = 1.0

    bg_rgba = _safe_linear_rgba(_pick(recipe, "bgColor", "#1b2030"), "#1b2030")
    swatches = []
    if bg_mode == "solid":
        cam_bg.inputs["Color"].default_value = bg_rgba
        swatches.append(cam_bg.inputs["Color"])
    elif bg_mode == "gradient":
        top_rgba = _safe_linear_rgba(_pick(recipe, "bgColorTop", "#0f1320"), "#0f1320")
        tex_coord = nt.nodes.new("ShaderNodeTexCoord")
        sep = nt.nodes.new("ShaderNodeSeparateXYZ")
        fac_in, color1_in, color2_in, result_out = _color_mix_node(nt, "MIX")
        color1_in.default_value = bg_rgba
        color2_in.default_value = top_rgba
        swatches.extend((color1_in, color2_in))
        nt.links.new(tex_coord.outputs["Window"], sep.inputs["Vector"])
        nt.links.new(sep.outputs["Y"], fac_in)
        nt.links.new(result_out, cam_bg.inputs["Color"])
    elif bg_mode == "image":
        raw_path = str(_pick(recipe, "bgImagePath", "")).strip()
        loaded = None
        if raw_path and Path(raw_path).is_file():
            try:
                candidate = bpy.data.images.load(raw_path, check_existing=True)
                if candidate.size[0] > 0 and candidate.size[1] > 0:
                    loaded = candidate
                    try:
                        loaded.pack()
                    except Exception:
                        pass
            except Exception:
                loaded = None
        if loaded is not None:
            img_w, img_h = loaded.size[0], loaded.size[1]
            img_aspect = img_w / img_h
            out_aspect = (res_x / res_y) if (res_x > 0 and res_y > 0) else img_aspect
            # Cover-fit around UV center (0.5, 0.5) so no edge stretches or letterboxes.
            if img_aspect > out_aspect:
                sx, sy = out_aspect / img_aspect, 1.0
            else:
                sx, sy = 1.0, img_aspect / out_aspect
            tex_coord = nt.nodes.new("ShaderNodeTexCoord")
            mapping = nt.nodes.new("ShaderNodeMapping")
            mapping.vector_type = "POINT"
            mapping.inputs["Scale"].default_value = (sx, sy, 1.0)
            mapping.inputs["Location"].default_value = (0.5 * (1.0 - sx), 0.5 * (1.0 - sy), 0.0)
            tex_img = nt.nodes.new("ShaderNodeTexImage")
            tex_img.image = loaded
            tex_img.extension = "EXTEND"
            nt.links.new(tex_coord.outputs["Window"], mapping.inputs["Vector"])
            nt.links.new(mapping.outputs["Vector"], tex_img.inputs["Vector"])
            # Blend transparent PNG pixels over bgColor instead of exposing hidden RGB.
            fac_in, color1_in, color2_in, result_out = _color_mix_node(nt, "MIX")
            color1_in.default_value = bg_rgba
            swatches.append(color1_in)
            nt.links.new(tex_img.outputs["Alpha"], fac_in)
            nt.links.new(tex_img.outputs["Color"], color2_in)
            nt.links.new(result_out, cam_bg.inputs["Color"])
        else:
            cam_bg.inputs["Color"].default_value = bg_rgba
            swatches.append(cam_bg.inputs["Color"])

    nt.links.new(light_path.outputs["Is Camera Ray"], mix_shader.inputs["Fac"])
    nt.links.new(gi_bg.outputs["Background"], mix_shader.inputs[1])
    nt.links.new(cam_bg.outputs["Background"], mix_shader.inputs[2])
    nt.links.new(mix_shader.outputs["Shader"], out.inputs["Surface"])
    return swatches


def _srgb_encode(value):
    """Scene-linear channel to display sRGB in [0, 1]."""
    value = max(0.0, min(1.0, value))
    return value * 12.92 if value <= 0.0031308 else 1.055 * value ** (1.0 / 2.4) - 0.055


def _srgb_decode(value):
    """Display sRGB channel to scene-linear."""
    value = max(0.0, min(1.0, value))
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def _view_transform_preview(scene, colors):
    """Run linear RGB colours through the scene's view transform, look and exposure.

    Uses Image.save_render (the same colour-management path as the final still) on a
    tiny float strip and returns the 8-bit display values as floats in [0, 1].
    """
    import os
    import tempfile

    img = bpy.data.images.new("_simpflow_cm_probe", len(colors), 1, alpha=False, float_buffer=True)
    img.pixels = [v for c in colors for v in (c[0], c[1], c[2], 1.0)]
    settings = scene.render.image_settings
    saved = (settings.file_format, settings.color_mode, settings.color_depth,
             scene.render.dither_intensity)
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        settings.file_format, settings.color_mode, settings.color_depth = "PNG", "RGB", "8"
        scene.render.dither_intensity = 0.0
        img.save_render(path, scene=scene)
        out = bpy.data.images.load(path)
        try:
            vals = list(out.pixels[:])  # byte PNG: raw display values / 255
        finally:
            bpy.data.images.remove(out)
    finally:
        (settings.file_format, settings.color_mode, settings.color_depth,
         scene.render.dither_intensity) = saved
        bpy.data.images.remove(img)
        try:
            os.remove(path)
        except OSError:
            pass
    return [vals[i * 4:i * 4 + 3] for i in range(len(colors))]


def _compensate_backdrop(scene, swatches, iterations=12):
    """Pre-distort camera-only backdrop colours so they display as the user's hex.

    Filmic (plus any look/exposure) darkens and desaturates flat colours, so a #1b2030
    backdrop otherwise lands near #14192b. Only the camera-ray world colours change; the
    GI world, lamps and subject materials are untouched, so subject lighting is identical.
    Colours outside Filmic's display range (e.g. pure white) get as close as Filmic allows.
    Any failure leaves the uncompensated colours in place.
    """
    view = scene.view_settings
    if not swatches or (view.view_transform == "Standard" and view.look == "None"
                        and abs(view.exposure) < 1e-6 and abs(view.gamma - 1.0) < 1e-6):
        return
    try:
        targets = [[_srgb_encode(v) for v in tuple(sock.default_value)[:3]] for sock in swatches]
        cur = [[_srgb_decode(v) for v in t] for t in targets]
        best = [list(c) for c in cur]
        best_err = [float("inf")] * len(cur)
        for _ in range(iterations):
            outs = _view_transform_preview(scene, cur)
            settled = True
            for i, (got, want) in enumerate(zip(outs, targets)):
                err = max(abs(a - b) for a, b in zip(got, want))
                if err < best_err[i]:
                    best_err[i], best[i] = err, list(cur[i])
                settled = settled and err <= 0.5 / 255
                for ch in range(3):
                    want_lin, got_lin = _srgb_decode(want[ch]), _srgb_decode(got[ch])
                    if want_lin <= 0.0:
                        cur[i][ch] = 0.0
                    elif got_lin <= 1e-6:
                        cur[i][ch] = max(cur[i][ch] * 4.0, 1e-4)
                    else:
                        cur[i][ch] = min(64.0, cur[i][ch] * want_lin / got_lin)
            if settled:
                break
        for sock, rgb in zip(swatches, best):
            alpha = tuple(sock.default_value)[3]
            sock.default_value = (rgb[0], rgb[1], rgb[2], alpha)
    except Exception as exc:  # never block a render over colour matching
        print(f"simpFlow: backdrop colour compensation skipped: {exc}")


def setup(style, angle, recipe=None):
    """Build the set once after baking. Calling orbit later preserves the mesh."""
    if style["version"] != 1:
        raise ValueError("Unsupported courier style version")
    recipe = recipe or {}
    scene = bpy.context.scene
    config = style["render"]
    base_res = int(_pick(recipe, "resolution", config["resolution"]))
    res_x = max(64, min(4096, int(_pick(recipe, "resolutionX", base_res))))
    res_y = max(64, min(4096, int(_pick(recipe, "resolutionY", base_res))))
    samples = int(_pick(recipe, "samples", config["samples"]))
    engine = _pick(recipe, "engine", "cycles_cpu")
    _configure_engine(scene, engine, config, samples, recipe, res_x, res_y)

    output_format = str(_pick(recipe, "outputFormat", "PNG")).upper()
    bg_mode = str(_pick(recipe, "backgroundMode", "studio")).strip().lower()
    transparent_bg = bool(_pick(recipe, "transparentBg", False)) or bg_mode == "transparent"
    show_backdrop = bool(_pick(recipe, "showBackdrop", True))
    show_plinth = bool(_pick(recipe, "showPlinth", True))

    scene.render.resolution_x = res_x
    scene.render.resolution_y = res_y
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_depth = "16" if output_format == "PNG16" else "8"
    scene.render.film_transparent = transparent_bg
    if transparent_bg or output_format == "PNG16":
        scene.render.image_settings.color_mode = "RGBA"
    scene.render.use_freestyle = False
    # Filmic fades flat artwork, so picture sculpts keep their own colors.
    keep_colors = recipe.get("sourceMode") == "image_sculpt"
    scene.view_settings.view_transform = "Standard" if keep_colors else "Filmic"
    scene.view_settings.look = "None" if keep_colors else "Medium High Contrast"
    scene.view_settings.exposure = float(_pick(recipe, "exposure", config["exposure"]))

    world_rgb = style.get("world", [0.19, 0.22, 0.27])
    world_linear = _linear(world_rgb) if isinstance(world_rgb, str) else tuple(world_rgb)
    scene.world = bpy.data.worlds.new("Soft sky")
    scene.world.color = world_linear[:3]
    swapped_bg = (not transparent_bg) and (bg_mode in ("solid", "gradient", "image"))
    backdrop_swatches = []
    if swapped_bg:
        backdrop_swatches = _configure_world_background(scene, world_linear, bg_mode, recipe, res_x, res_y)

    collection = bpy.data.collections.new("Studio")
    scene.collection.children.link(collection)
    root = bpy.data.objects.new("Turntable", None)
    collection.objects.link(root)
    finishes = {key: _finish(key, color) for key, color in style["set"].items()}
    plinth_objs = _plinth(root, finishes)
    backdrop_objs = _backdrop(root, finishes)
    if not show_plinth:
        for obj in plinth_objs:
            obj.hide_render = True
    if not show_backdrop or transparent_bg or swapped_bg:
        for obj in backdrop_objs:
            obj.hide_render = True
    stage_objs = set(plinth_objs) | set(backdrop_objs)

    camera = style["camera"]
    elevation = float(_pick(recipe, "elevation", camera["elevation"]))
    scale = float(_pick(recipe, "scale", camera["scale"]))
    center = Vector((0, 0, camera["target_z"]))
    tilt = radians(elevation)
    lens = bpy.data.cameras.new("Portrait")
    lens.sensor_width = 36.0
    lens.sensor_height = 36.0
    if res_x > res_y:
        # Anchor vertical framing on widescreen renders so cap and plinth stay in view.
        lens.sensor_fit = "VERTICAL"
    elif res_y > res_x:
        lens.sensor_fit = "HORIZONTAL"
    else:
        lens.sensor_fit = "AUTO"
    camera_type = str(_pick(recipe, "cameraType", "ortho")).lower()
    if camera_type == "persp":
        lens.type = "PERSP"
        lens.lens = max(24.0, min(135.0, float(_pick(recipe, "focalLength", 50.0))))
        dist = scale * (lens.lens / 36.0) * 1.15
        eye = center + Vector((0, -dist * cos(tilt), dist * sin(tilt)))
        if bool(_pick(recipe, "dofEnabled", False)):
            lens.dof.use_dof = True
            lens.dof.focus_distance = (center - eye).length
            lens.dof.aperture_fstop = max(1.4, min(16.0, float(_pick(recipe, "dofFstop", 2.8))))
    else:
        lens.type = "ORTHO"
        lens.ortho_scale = scale
        eye = center + Vector((0, -10*cos(tilt), 10*sin(tilt)))
    scene.camera = _obj(root, "Portrait", lens, eye)
    scene.camera.rotation_euler = (center - eye).to_track_quat("-Z", "Y").to_euler()

    light_intensity = max(0.25, min(2.5, float(_pick(recipe, "lightIntensity", 1.0))))
    rim_intensity = max(0.0, min(3.0, float(_pick(recipe, "rimIntensity", 1.0))))
    light_yaw = max(-180.0, min(180.0, float(_pick(recipe, "lightYaw", 0.0))))
    light_rig = _obj(root, "LightRig", None)
    light_rig.rotation_euler.z = radians(light_yaw)
    for lamp in style["lights"]:
        light = bpy.data.lights.new(lamp["name"], "AREA")
        light.shape = "DISK"
        light.size = lamp["size"]
        gain = light_intensity * (rim_intensity if lamp["name"].lower() == "rim" else 1.0)
        light.energy = lamp["power"] * gain
        light.color = _linear(lamp["color"])
        obj = _obj(light_rig, lamp["name"], light, lamp["position"])
        obj.rotation_euler = (center - obj.location).to_track_quat("-Z", "Y").to_euler()

    mode = _apply_shading(scene, style, finishes, stage_objs)
    color_look = _pick(recipe, "colorLook", None)
    if color_look and mode != "flat":
        scene.view_settings.look = str(color_look)
    # View transform, look and exposure are final here; match the backdrop to the chosen hex.
    _compensate_backdrop(scene, backdrop_swatches)
    sharpen = max(0.0, min(1.0, float(_pick(recipe, "sharpen", 0.0))))
    if sharpen > 0:
        flt = _append_compositor_node(scene, "CompositorNodeFilter")
        flt.filter_type = "SHARPEN"
        flt.inputs["Fac"].default_value = sharpen
    orbit(angle)
