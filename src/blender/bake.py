"""Tiered retopology and Cycles transfer for the courier's ellipsoid body."""

import bpy
from mathutils import Matrix

# Detail tier presets: (uv_segments, uv_rings, bake_resolution, map_subdir).
TIERS = {
    "Low": (44, 36, 1024, "low"),
    "Medium": (80, 64, 2048, ""),
    "High": (128, 96, 4096, "high"),
}

# Generic imported/sculpted mesh presets: (bake_resolution, map_subdir, target_tris).
GENERIC_TIERS = {
    "Low": (1024, "low", 18_000),
    "Medium": (2048, "", 45_000),
    "High": (4096, "high", 100_000),
}


def _mix_multiply(nodes, factor=0.35):
    """Create a color multiply node compatible with both Blender 3.x and 4.x."""
    if hasattr(bpy.types, "ShaderNodeMix"):
        node = nodes.new("ShaderNodeMix")
        node.data_type = "RGBA"
        node.blend_type = "MULTIPLY"
        rgba_inputs = [socket for socket in node.inputs if socket.type == "RGBA"]
        out_socket = next(socket for socket in node.outputs if socket.type == "RGBA")
        node.inputs[0].default_value = factor
        return node, rgba_inputs[0], rgba_inputs[1], out_socket
    node = nodes.new("ShaderNodeMixRGB")
    node.blend_type = "MULTIPLY"
    node.inputs[0].default_value = factor
    return node, node.inputs[1], node.inputs[2], node.outputs[0]


def _transfer(scene, nodes, tex_dir, size, cage_extrusion=0.03, max_ray_distance=0.1, margin=12):
    """Bake the selected source onto the active mesh and return texture outputs."""
    textures = {}
    for row, channel in enumerate(("DIFFUSE", "AO", "ROUGHNESS", "NORMAL")):
        image = bpy.data.images.new("Courier " + channel, size, size, alpha=False)
        if channel != "DIFFUSE":
            image.colorspace_settings.name = "Non-Color"
        texture = nodes.new("ShaderNodeTexImage")
        texture.image = image
        texture.location = (-900, 500 - row * 310)
        nodes.active = texture
        # Only ambient occlusion needs multiple rays per sample point.
        scene.cycles.samples = 8 if channel == "AO" else 1
        options = {"pass_filter": {"COLOR"}} if channel == "DIFFUSE" else {}
        try:
            result = bpy.ops.object.bake(
                type=channel, use_selected_to_active=True, use_clear=True,
                cage_extrusion=cage_extrusion, max_ray_distance=max_ray_distance,
                margin=margin, **options
            )
        except Exception as exc:
            raise RuntimeError(f"Cycles bake failed for {channel} at {size}px: {exc}") from exc
        if "FINISHED" not in result:
            raise RuntimeError(f"Cycles bake failed for {channel} at {size}px: {result}")
        image.file_format = "PNG"
        image.filepath_raw = str(tex_dir / (channel.lower() + ".png"))
        image.save()
        textures[channel] = texture.outputs["Color"]
    return textures


def _adjust_details(root, body_target, detail):
    """Apply tier-specific mesh complexity adjustments to Courier silhouette details."""
    if root is None or detail == "Medium":
        return
    for obj in list(root.children):
        if obj.type != "MESH" or obj == body_target:
            continue
        poly_count = len(obj.data.polygons)
        if detail == "Low" and poly_count > 150:
            # Preserve small accents (e.g. strap, eye glints) while reducing heavy ellipsoids.
            mod = obj.modifiers.new("Tier Decimate", "DECIMATE")
            mod.ratio = 0.45
            bpy.context.view_layer.objects.active = obj
            bpy.ops.object.modifier_apply(modifier=mod.name)
        elif detail == "High" and poly_count > 100:
            mod = obj.modifiers.new("Tier Subsurf", "SUBSURF")
            mod.levels = 1
            mod.render_levels = 1
            bpy.context.view_layer.objects.active = obj
            bpy.ops.object.modifier_apply(modifier=mod.name)


def optimize(dense_body, output_dir, detail="Medium"):
    """Replace the archived courier body with a tiered UV mesh and bake maps.

    Expects the centered, axis-aligned ellipsoid built by character.build.
    Run after saving the dense scene, with removable props in the tray.
    """
    if detail not in TIERS:
        raise ValueError(f"Unsupported detail tier: {detail}")
    segments, rings, size, subdir = TIERS[detail]
    output_dir = output_dir.resolve()
    tex_dir = output_dir / subdir if subdir else output_dir
    tex_dir.mkdir(parents=True, exist_ok=True)

    bpy.ops.object.select_all(action="DESELECT")
    bpy.ops.mesh.primitive_uv_sphere_add(segments=segments, ring_count=rings, radius=1)
    target = bpy.context.object
    target.name = f"Courier Body {detail}"
    # The positive corner of a centered ellipsoid gives its three local radii.
    target.data.transform(Matrix.Diagonal((*dense_body.bound_box[6], 1)))
    target.matrix_world = dense_body.matrix_world.copy()
    bpy.ops.object.shade_smooth()
    dense_body.select_set(True)

    material = bpy.data.materials.new(f"Courier {detail} {size // 1024}K")
    material.use_nodes = True
    target.data.materials.append(material)
    nodes = material.node_tree.nodes
    link = material.node_tree.links.new
    scene = bpy.context.scene
    engine, samples, device = scene.render.engine, scene.cycles.samples, scene.cycles.device
    try:
        scene.render.engine = "CYCLES"
        scene.cycles.device = "CPU"
        maps = _transfer(scene, nodes, tex_dir, size)
    finally:
        scene.render.engine = engine
        scene.cycles.samples = samples
        scene.cycles.device = device

    _wire_baked_material(nodes, link, maps)

    for collection in set(dense_body.users_collection) - set(target.users_collection):
        collection.objects.link(target)
    for collection in set(target.users_collection) - set(dense_body.users_collection):
        collection.objects.unlink(target)
    bpy.data.objects.remove(dense_body, do_unlink=True)
    _adjust_details(bpy.data.objects.get("Courier silhouette"), target, detail)
    return target


def _wire_baked_material(nodes, link, maps):
    """Connect baked DIFFUSE, AO, ROUGHNESS, and NORMAL outputs to Principled BSDF."""
    shader = nodes.get("Principled BSDF")
    multiply, in_a, in_b, out_color = _mix_multiply(nodes, factor=0.35)
    multiply.location = (-430, 380)
    link(maps["DIFFUSE"], in_a)
    link(maps["AO"], in_b)
    link(out_color, shader.inputs["Base Color"])
    link(maps["ROUGHNESS"], shader.inputs["Roughness"])
    normal = nodes.new("ShaderNodeNormalMap")
    normal.location = (-430, -320)
    link(maps["NORMAL"], normal.inputs["Color"])
    link(normal.outputs["Normal"], shader.inputs["Normal"])


def finish_sculpt(subject, detail="Medium"):
    """Prepare a picture sculpt without baking, so the original pixels stay sharp."""
    if detail not in GENERIC_TIERS:
        raise ValueError(f"Unsupported detail tier: {detail}")
    target_tris = GENERIC_TIERS[detail][2]
    tri_count = sum(len(face.vertices) - 2 for face in subject.data.polygons)
    if tri_count > target_tris:
        mod = subject.modifiers.new("Tier Decimate", "DECIMATE")
        # The modifier triangulates first, so the ratio applies to triangles.
        mod.ratio = target_tris / tri_count
        bpy.context.view_layer.objects.active = subject
        bpy.ops.object.modifier_apply(modifier=mod.name)
    for face in subject.data.polygons:
        face.use_smooth = True
    subject.name = f"Subject {detail}"
    for material in subject.data.materials:
        shader = material.node_tree.nodes.get("Principled BSDF")
        shader.inputs["Roughness"].default_value = 0.6
        # A strong highlight turns dark artwork gray. The input was renamed in Blender 4.0.
        for name in ("Specular", "Specular IOR Level"):
            if name in shader.inputs:
                shader.inputs[name].default_value = 0.2
    return subject


def optimize_generic(dense_obj, output_dir, detail="Medium"):
    """Optimize any imported or sculpted mesh and bake tiered PBR maps onto it."""
    if detail not in GENERIC_TIERS:
        raise ValueError(f"Unsupported detail tier: {detail}")
    size, subdir, target_tris = GENERIC_TIERS[detail]
    output_dir = output_dir.resolve()
    tex_dir = output_dir / subdir if subdir else output_dir
    tex_dir.mkdir(parents=True, exist_ok=True)

    target = dense_obj.copy()
    target.data = dense_obj.data.copy()
    target.name = f"Subject {detail}"
    for collection in dense_obj.users_collection:
        collection.objects.link(target)
    if not target.users_collection:
        bpy.context.scene.collection.objects.link(target)
    for face in target.data.polygons:
        face.use_smooth = True

    poly_count = len(target.data.polygons)
    tri_count = sum(len(face.vertices) - 2 for face in target.data.polygons)
    if poly_count > target_tris * 0.6 and tri_count > target_tris:
        mod = target.modifiers.new("Tier Decimate", "DECIMATE")
        mod.ratio = min(1.0, (target_tris * 0.5) / poly_count)
        bpy.context.view_layer.objects.active = target
        bpy.ops.object.modifier_apply(modifier=mod.name)
    elif detail == "High" and 0 < poly_count < 30_000:
        mod = target.modifiers.new("Tier Subsurf", "SUBSURF")
        mod.levels = 1
        mod.render_levels = 1
        bpy.context.view_layer.objects.active = target
        bpy.ops.object.modifier_apply(modifier=mod.name)

    if not target.data.uv_layers:
        target.data.uv_layers.new(name="UVMap")
        bpy.ops.object.select_all(action="DESELECT")
        target.select_set(True)
        bpy.context.view_layer.objects.active = target
        bpy.ops.object.mode_set(mode="EDIT")
        try:
            bpy.ops.mesh.select_all(action="SELECT")
            bpy.ops.uv.smart_project(angle_limit=1.15, island_margin=0.02)
        finally:
            bpy.ops.object.mode_set(mode="OBJECT")

    # Replace copied material slots on target so bakes write to the fresh shader node tree.
    material = bpy.data.materials.new(f"Subject {detail} {size // 1024}K")
    material.use_nodes = True
    target.data.materials.clear()
    target.data.materials.append(material)

    bpy.ops.object.select_all(action="DESELECT")
    target.select_set(True)
    dense_obj.select_set(True)
    bpy.context.view_layer.objects.active = target

    nodes = material.node_tree.nodes
    link = material.node_tree.links.new
    scene = bpy.context.scene
    engine, samples, device = scene.render.engine, scene.cycles.samples, scene.cycles.device
    try:
        scene.render.engine = "CYCLES"
        scene.cycles.device = "CPU"
        maps = _transfer(
            scene, nodes, tex_dir, size,
            cage_extrusion=0.05, max_ray_distance=0.2, margin=12
        )
    finally:
        scene.render.engine = engine
        scene.cycles.samples = samples
        scene.cycles.device = device

    _wire_baked_material(nodes, link, maps)
    bpy.data.objects.remove(dense_obj, do_unlink=True)
    return target
