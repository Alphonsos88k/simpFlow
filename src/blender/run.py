"""Blender entry point for building or reusing one approved procedural character."""
import inspect
import json
from pathlib import Path
import shutil
import subprocess
import sys
from xml.etree import ElementTree

import bpy
from mathutils import Vector

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
from character import _cap, _paint, apply_pose, build, equip
from bake import TIERS, finish_sculpt, optimize, optimize_generic
import stage

# Triangle budgets per detail tier: (min_bare, max_equipped).
BUDGETS = {
    "Low": (10_000, 25_000),
    "Medium": (30_000, 80_000),
    "High": (80_000, 200_000),
}
CUSTOM_MODES = ("image_sculpt", "mesh_import", "ai_endpoint")
DEFAULT_CAP_PALETTE = {
    "ink": "#1f2438",
    "cream": "#f5e9d3",
    "orange": "#f08a24",
    "accent": "#d94e34",
}


def triangles():
    """Count visible character geometry before adding the studio set."""
    return sum(len(face.vertices) - 2 for obj in bpy.context.scene.objects
               if obj.type == "MESH" and not obj.hide_render for face in obj.data.polygons)


def _parse_svg(recipe):
    """Extract palette swatches and base ellipsoid proportions from the source SVG."""
    svg = ElementTree.parse(ROOT / recipe["source"])
    parts = {part.get("id"): part for part in svg.iter() if part.get("id")}
    palette = {key: parts[key].get("fill") for key in ("ink", "cream", "orange", "leather", "accent")}
    palette = recipe.get("palette") or palette
    ellipse = parts["ink"]
    width = float(ellipse.get("rx")) / 109
    height = float(ellipse.get("ry")) / 150
    return palette, width, height


def _resolve_path(value):
    """Resolve absolute paths directly and relative paths against the project root."""
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


def _has_base_color_texture(obj):
    """Return True if any material on obj drives Principled BSDF Base Color with an image."""
    for mat in obj.data.materials:
        if not mat or not mat.use_nodes or not mat.node_tree:
            continue
        shader = mat.node_tree.nodes.get("Principled BSDF")
        if not shader:
            continue
        inp = shader.inputs.get("Base Color")
        if inp and inp.is_linked:
            for link in inp.links:
                if link.from_node.type == "TEX_IMAGE" and link.from_node.image:
                    return True
    return False


def _bind_texture(obj, tex_path):
    """Bind an image texture to Principled BSDF Base Color when none is present."""
    mat = bpy.data.materials.new("Subject Material")
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    shader = nodes.get("Principled BSDF")
    tex = nodes.new("ShaderNodeTexImage")
    tex.image = bpy.data.images.load(str(tex_path.resolve()))
    mat.node_tree.links.new(tex.outputs["Color"], shader.inputs["Base Color"])
    obj.data.materials.clear()
    obj.data.materials.append(mat)


def _add_empty(name, location, parent):
    """Create a socket empty parented to the shared character root."""
    obj = bpy.data.objects.new(name, None)
    bpy.context.scene.collection.objects.link(obj)
    obj.empty_display_size = .13
    obj.location = location
    obj.parent = parent
    return obj


def _save_raw_blender_image(scene, img, target, file_format, color_mode, quality=94):
    """Save an already tone-mapped image without double-applying view transforms."""
    settings = scene.render.image_settings
    prev_fmt, prev_mode, prev_quality = settings.file_format, settings.color_mode, settings.quality
    view = scene.view_settings
    prev_vt, prev_look, prev_exp, prev_gamma = view.view_transform, view.look, view.exposure, view.gamma
    try:
        settings.file_format = file_format
        settings.color_mode = color_mode
        settings.quality = quality
        view.view_transform = "Raw"
        view.look = "None"
        view.exposure = 0.0
        view.gamma = 1.0
        img.save_render(str(target), scene=scene)
    finally:
        settings.file_format = prev_fmt
        settings.color_mode = prev_mode
        settings.quality = prev_quality
        view.view_transform = prev_vt
        view.look = prev_look
        view.exposure = prev_exp
        view.gamma = prev_gamma
        bpy.data.images.remove(img)


def _export_with_blender_jpeg(scene, render_png, target):
    """Convert render.png to JPEG composited over #16161e without double tone-mapping."""
    img = bpy.data.images.load(str(render_png))
    pixels = list(img.pixels)
    bg_r, bg_g, bg_b = 22 / 255.0, 22 / 255.0, 30 / 255.0
    for i in range(0, len(pixels), 4):
        alpha = pixels[i + 3]
        inv = 1.0 - alpha
        pixels[i] = pixels[i] * alpha + bg_r * inv
        pixels[i + 1] = pixels[i + 1] * alpha + bg_g * inv
        pixels[i + 2] = pixels[i + 2] * alpha + bg_b * inv
        pixels[i + 3] = 1.0
    img.pixels.foreach_set(pixels)
    _save_raw_blender_image(scene, img, target, "JPEG", "RGB", quality=94)


def _export_with_blender_webp(scene, render_png, target):
    """Save render.png as alpha-preserving WebP on Blender 3.2+ builds."""
    settings = scene.render.image_settings
    if "WEBP" not in [item.identifier for item in settings.bl_rna.properties["file_format"].enum_items]:
        return False
    img = bpy.data.images.load(str(render_png))
    _save_raw_blender_image(scene, img, target, "WEBP", "RGBA", quality=94)
    return True


def _export_with_pillow(render_png, target, output_format):
    """Convert render.png via in-process Pillow, returning True on success."""
    try:
        from PIL import Image
    except ImportError:
        return False
    with Image.open(render_png) as img:
        if output_format == "JPEG":
            bg = Image.new("RGB", img.size, (22, 22, 30))
            if img.mode in ("RGBA", "LA") or "transparency" in img.info:
                rgba = img.convert("RGBA")
                bg.paste(rgba, mask=rgba.split()[3])
            else:
                bg.paste(img.convert("RGB"))
            bg.save(target, "JPEG", quality=94)
        else:
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA")
            img.save(target, "WEBP", quality=94)
    return True


def _export_with_host_pillow(render_png, target, output_format):
    """Fallback for Blender builds lacking both Pillow and native WebP support."""
    py = shutil.which("python")
    if not py:
        return False
    script = (
        "import sys\n"
        "from PIL import Image\n"
        "src, dst, fmt = sys.argv[1:4]\n"
        "with Image.open(src) as img:\n"
        "    if fmt == 'JPEG':\n"
        "        bg = Image.new('RGB', img.size, (22, 22, 30))\n"
        "        if img.mode in ('RGBA', 'LA') or 'transparency' in img.info:\n"
        "            rgba = img.convert('RGBA')\n"
        "            bg.paste(rgba, mask=rgba.split()[3])\n"
        "        else:\n"
        "            bg.paste(img.convert('RGB'))\n"
        "        bg.save(dst, 'JPEG', quality=94)\n"
        "    else:\n"
        "        out = img if img.mode in ('RGB', 'RGBA') else img.convert('RGBA')\n"
        "        out.save(dst, 'WEBP', quality=94)\n"
    )
    res = subprocess.run([py, "-c", script, str(render_png), str(target), output_format], capture_output=True)
    return res.returncode == 0 and target.is_file()


def _export_image(scene, render_png, output, output_format):
    """Create WEBP or JPEG export while keeping render.png intact for preview."""
    if output_format == "WEBP":
        target = output / "render.webp"
        if _export_with_pillow(render_png, target, "WEBP"):
            return "render.webp"
        if _export_with_blender_webp(scene, render_png, target):
            return "render.webp"
        if _export_with_host_pillow(render_png, target, "WEBP"):
            return "render.webp"
        print("[simpFlow] WEBP export unavailable (no Pillow/WebP codec); keeping render.png.")
        return "render.png"
    if output_format == "JPEG":
        target = output / "render.jpg"
        if _export_with_pillow(render_png, target, "JPEG"):
            return "render.jpg"
        if _export_with_host_pillow(render_png, target, "JPEG"):
            return "render.jpg"
        _export_with_blender_jpeg(scene, render_png, target)
        return "render.jpg"
    return "render.png"


def _finalize_tier(root, body, cache, detail, width, height):
    """Bake/optimize the tier body + details and save the reusable tier checkpoint."""
    baked = optimize(body, cache, detail=detail)
    baked.parent = root
    root["base_scale"] = (width, width, height)
    root.scale = (width, width, height)
    bpy.context.view_layer.update()
    bpy.ops.file.pack_all()
    bpy.ops.wm.save_as_mainfile(filepath=str(cache / f"{detail.lower()}.blend"))


def _finalize_custom_tier(root, subject, cache, detail):
    """Bake/optimize an imported or sculpted subject and save the tier checkpoint."""
    if root.get("source_mode") == "image_sculpt":
        baked = finish_sculpt(subject, detail=detail)
    else:
        baked = optimize_generic(subject, cache, detail=detail)
    baked.parent = root
    bpy.context.view_layer.update()
    bpy.ops.file.pack_all()
    bpy.ops.wm.save_as_mainfile(filepath=str(cache / f"{detail.lower()}.blend"))


def construct_custom(recipe, cache, detail="Medium"):
    """Import an external mesh, normalize onto the plinth, archive dense.blend, and bake."""
    cache.mkdir(parents=True, exist_ok=True)
    mesh_path = _resolve_path(recipe["meshPath"])
    if not mesh_path.is_file():
        raise FileNotFoundError(f"Mesh file not found: {mesh_path}")
    tex_path = _resolve_path(recipe["texturePath"]) if recipe.get("texturePath") else None

    bpy.ops.wm.read_factory_settings(use_empty=True)
    suffix = mesh_path.suffix.lower()
    if suffix == ".obj":
        # Blender's bpy.ops returns lazy proxies, so hasattr() is always True.
        if "obj_import" in dir(bpy.ops.wm):
            bpy.ops.wm.obj_import(filepath=str(mesh_path), forward_axis="Y", up_axis="Z")
        else:
            # Preserve authored (+Z up, -Y front) coords instead of Y-up conversion.
            bpy.ops.import_scene.obj(filepath=str(mesh_path), axis_forward="Y", axis_up="Z")
    elif suffix in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=str(mesh_path))
    else:
        raise ValueError(f"Unsupported mesh extension: {suffix}")

    meshes = [obj for obj in bpy.context.scene.objects if obj.type == "MESH"]
    if not meshes:
        raise ValueError(f"No mesh objects found in {mesh_path}")

    bpy.ops.object.select_all(action="DESELECT")
    for obj in meshes:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    if len(meshes) > 1:
        bpy.ops.object.join()
    subject = bpy.context.view_layer.objects.active
    subject.name = "Subject"

    world_matrix = subject.matrix_world.copy()
    subject.parent = None
    subject.matrix_world = world_matrix
    for obj in list(bpy.data.objects):
        if obj != subject:
            bpy.data.objects.remove(obj, do_unlink=True)

    bpy.ops.object.select_all(action="DESELECT")
    subject.select_set(True)
    bpy.context.view_layer.objects.active = subject
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

    corners = [subject.matrix_world @ Vector(corner) for corner in subject.bound_box]
    min_x, max_x = min(c.x for c in corners), max(c.x for c in corners)
    min_y, max_y = min(c.y for c in corners), max(c.y for c in corners)
    min_z, max_z = min(c.z for c in corners), max(c.z for c in corners)
    cx, cy = (min_x + max_x) * 0.5, (min_y + max_y) * 0.5
    max_dim = max(max_x - min_x, max_y - min_y, max_z - min_z)
    if max_dim <= 0:
        raise ValueError("Imported mesh has zero bounding box extent")
    scale_factor = 2.85 / max_dim
    subject.location = (-cx, -cy, -min_z)
    bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)
    subject.scale = (scale_factor, scale_factor, scale_factor)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    bpy.context.view_layer.update()

    if tex_path and tex_path.is_file() and not _has_base_color_texture(subject):
        _bind_texture(subject, tex_path)

    corners = [subject.matrix_world @ Vector(corner) for corner in subject.bound_box]
    min_x, max_x = min(c.x for c in corners), max(c.x for c in corners)
    min_z, max_z = min(c.z for c in corners), max(c.z for c in corners)
    mid_z = (min_z + max_z) * 0.5

    root = bpy.data.objects.new("Courier silhouette", None)
    bpy.context.scene.collection.objects.link(root)
    root["base_scale"] = [1.0, 1.0, 1.0]
    root["source_mode"] = recipe.get("sourceMode") or "mesh_import"
    subject.parent = root
    sockets = {
        "head_top": _add_empty("head_top", (0.0, 0.0, max_z), root),
        "neck": _add_empty("neck", (0.0, 0.0, mid_z), root),
        "hand_L": _add_empty("hand_L", (max_x, 0.0, mid_z * 0.65), root),
        "hand_R": _add_empty("hand_R", (min_x, 0.0, mid_z * 0.65), root),
    }

    cap_palette = {**DEFAULT_CAP_PALETTE, **(recipe.get("palette") or {})}
    hat = _cap(
        _paint("accent", cap_palette["accent"]),
        _paint("ink", cap_palette["ink"]),
        _paint("orange", cap_palette["orange"]),
        _paint("cream", cap_palette["cream"]),
    )
    equip(hat, sockets, False)
    root["dense_triangles"] = triangles()
    bpy.ops.wm.save_as_mainfile(filepath=str(cache / "dense.blend"))
    _finalize_custom_tier(root, subject, cache, detail)


def construct(recipe, cache, detail="Medium"):
    """Map the named SVG fills and body ellipse to a fixed courier topology."""
    cache.mkdir(parents=True, exist_ok=True)
    palette, width, height = _parse_svg(recipe)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    body, hat, sockets = build(palette)
    root = bpy.data.objects.new("Courier silhouette", None)
    bpy.context.scene.collection.objects.link(root)
    for obj in list(bpy.context.scene.objects):
        if obj.parent is None and obj not in (hat, root, body):
            obj.parent = root
    # Bake in canonical coordinates. The group transform applies equally to all parts.
    root["dense_triangles"] = triangles()
    root["base_scale"] = (width, width, height)
    bpy.ops.wm.save_as_mainfile(filepath=str(cache / "dense.blend"))
    _finalize_tier(root, body, cache, detail, width, height)


def render(recipe_path, cache):
    """Load or derive a tier checkpoint, apply snap state, and render."""
    output = recipe_path.parent
    recipe = json.loads(recipe_path.read_text(encoding="utf8"))
    if recipe.get("version") != 1:
        raise ValueError("Unsupported recipe version; expected version 1")
    detail = recipe.get("detail", "Medium")
    if detail not in TIERS:
        raise ValueError(f"Unsupported detail tier: {detail}")
    source_mode = recipe.get("sourceMode") or "courier"
    if source_mode not in ("courier", *CUSTOM_MODES):
        raise ValueError(f"Unsupported sourceMode: {source_mode}")
    is_custom = source_mode in CUSTOM_MODES

    tier_file = f"{detail.lower()}.blend"
    checkpoint = cache / tier_file
    dense_checkpoint = cache / "dense.blend"
    if checkpoint.is_file():
        bpy.ops.wm.open_mainfile(filepath=str(checkpoint))
        reused = True
    elif dense_checkpoint.is_file():
        # Reuse the immutable dense master without rebuilding geometry from scratch.
        bpy.ops.wm.open_mainfile(filepath=str(dense_checkpoint))
        objects = bpy.data.objects
        root = objects["Courier silhouette"]
        if is_custom:
            _finalize_custom_tier(root, objects["Subject"], cache, detail)
        else:
            if "base_scale" in root:
                width, _, height = root["base_scale"]
            else:
                _, width, height = _parse_svg(recipe)
            _finalize_tier(root, objects["Courier"], cache, detail, width, height)
        reused = False
    elif is_custom:
        construct_custom(recipe, cache, detail=detail)
        reused = False
    else:
        construct(recipe, cache, detail=detail)
        reused = False

    objects = bpy.data.objects
    root = objects["Courier silhouette"]
    sockets = {k: objects[k] for k in ("neck", "head_top", "hand_L", "hand_R")}
    hat = objects["Courier cap"]

    width_scale = float(recipe.get("widthScale", 1.0))
    height_scale = float(recipe.get("heightScale", 1.0))
    if width_scale <= 0 or height_scale <= 0:
        raise ValueError("widthScale and heightScale must be positive")
    base_w, _, base_h = root["base_scale"] if "base_scale" in root else root.scale
    root.scale = (base_w * width_scale, base_w * width_scale, base_h * height_scale)

    bare = triangles()
    socket_name = equip(hat, sockets, recipe["equipped"], recipe.get("socket", "head_top"))
    pose_name = apply_pose(root, recipe.get("pose", "neutral"))
    total = triangles()
    min_tris, max_tris = BUDGETS[detail]
    if is_custom:
        if not bare <= total <= max_tris:
            raise ValueError(f"Outside {detail} ceiling (<={max_tris}): bare={bare}, total={total}")
    elif not min_tris <= bare <= total <= max_tris:
        raise ValueError(f"Outside {detail} budget ({min_tris}..{max_tris}): bare={bare}, total={total}")

    style = json.loads(_resolve_path(recipe["style"]).read_text(encoding="utf8"))
    if "recipe" in inspect.signature(stage.setup).parameters:
        stage.setup(style, recipe["angle"], recipe=recipe)
    else:
        stage.setup(style, recipe["angle"])

    scene = bpy.context.scene
    render_png = output / "render.png"
    scene.render.filepath = str(render_png)
    bpy.ops.wm.save_as_mainfile(filepath=str(output / "scene.blend"))
    try:
        bpy.ops.render.render(write_still=True)
    except RuntimeError as exc:
        # Fall back to CPU once if a Cycles GPU driver/device fails at render time.
        if scene.render.engine == "CYCLES" and scene.cycles.device == "GPU":
            print(f"[simpFlow] Cycles GPU render failed ({exc}); retrying on CPU.")
            scene.cycles.device = "CPU"
            bpy.ops.render.render(write_still=True)
        else:
            raise
    output_format = recipe.get("outputFormat", "PNG")
    export_file = _export_image(scene, render_png, output, output_format)
    report = dict(
        version=bpy.app.version_string,
        reused=reused,
        bare=bare,
        triangles=total,
        dense=root["dense_triangles"],
        parent=hat.parent.name if hat.parent else None,
        cap=list(hat.matrix_world.translation),
        detail=detail,
        style=style.get("name", recipe["style"]),
        engine=scene.render.engine,
        socket=socket_name,
        pose=pose_name,
        width=scene.render.resolution_x,
        height=scene.render.resolution_y,
        outputFormat=output_format,
        cameraType=recipe.get("cameraType", "ortho"),
        transparentBg=bool(recipe.get("transparentBg", False)),
        qualityPreset=recipe.get("qualityPreset", "draft"),
        directionMode=recipe.get("directionMode", "none"),
        exportFile=export_file,
    )
    (output / "report.json").write_text(json.dumps(report, indent=2), encoding="utf8")


if __name__ == "__main__":
    render(*map(Path, sys.argv[sys.argv.index("--") + 1:]))

