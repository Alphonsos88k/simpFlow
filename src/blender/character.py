"""Procedural courier. +Z is up, -Y is the front, coordinates in scene units."""

from math import cos, sin, pi

import bpy
from mathutils import Matrix

# Local (location, rotation_euler, scale) relative to each attachment socket.
SOCKET_TRANSFORMS = {
    "head_top": ((0, 0, 0), (0, 0, 0), (1, 1, 1)),
    "neck": ((0, -.96, -.08), (.22, 0, 0), (.54, .54, .54)),
    "hand_L": ((.15, -.1, -.05), (.15, .4, -.35), (.62, .62, .62)),
    "hand_R": ((-.15, -.1, -.05), (.15, -.4, .35), (.62, .62, .62)),
}
POSES = ("neutral", "cheer", "action")


def _paint(name, color, roughness=.47):
    """Create a Principled material from an sRGB hex swatch."""
    def linear(v):
        """Convert one sRGB byte to linear light."""
        c = int(v, 16) / 255
        return c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4

    rgba = tuple(linear(color[i:i + 2]) for i in (1, 3, 5)) + (1,)
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    mat.diffuse_color = rgba
    shader = mat.node_tree.nodes.get("Principled BSDF")
    shader.inputs["Base Color"].default_value = rgba
    shader.inputs["Roughness"].default_value = roughness
    return mat


def _empty(name, location, collection):
    """Add a named transform for a socket or prop."""
    obj = bpy.data.objects.new(name, None)
    collection.objects.link(obj)
    obj.empty_display_size = .13
    obj.location = location
    return obj


def _finish(obj, mat, parent=None):
    """Smooth a mesh and group any prop pieces under their root."""
    obj.data.materials.append(mat)
    for face in obj.data.polygons:
        face.use_smooth = True
    if parent:
        for collection in list(obj.users_collection):
            collection.objects.unlink(obj)
        parent.users_collection[0].objects.link(obj)
        obj.parent = parent
    return obj


def _oval(name, mat, location, radii, rotation=(0, 0, 0), resolution=(36, 21), parent=None):
    """Make a UV ellipsoid with baked scale and a centered origin."""
    bpy.ops.mesh.primitive_uv_sphere_add(segments=resolution[0], ring_count=resolution[1],
                                         location=location, calc_uvs=True)
    obj = bpy.context.object
    obj.name = name
    obj.scale = radii
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    obj.rotation_euler = rotation
    return _finish(obj, mat, parent)


def _block(name, mat, location, radii, bevel, rotation=(0, 0, 0), parent=None):
    """Make a rounded solid with the bevel applied for triangle accounting."""
    bpy.ops.mesh.primitive_cube_add(size=2, location=location)
    obj = bpy.context.object
    obj.name = name
    obj.scale = radii
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    obj.rotation_euler = rotation
    edge = obj.modifiers.new("Soft corners", "BEVEL")
    edge.width = bevel
    edge.segments = 5
    if hasattr(obj.data, "use_auto_smooth"):
        obj.data.use_auto_smooth = True
    edge.harden_normals = True
    bpy.ops.object.modifier_apply(modifier=edge.name)
    return _finish(obj, mat, parent)


def _surface(name, mat, verts, faces):
    """Link a custom surface to the active collection."""
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    return _finish(obj, mat)


def _point(lon, lat, offset):
    """Sample the courier's ellipsoid with clearance for layered details."""
    return ((1.09 + offset) * sin(lon) * cos(lat),
            -(.89 + offset) * cos(lon) * cos(lat),
            1.7 + (1.5 + offset) * sin(lat))


def _bib(cream):
    """Interpolate the mirrored outline of a heart-shaped face and bib."""
    right = [(0, .66), (.38, .80), (.72, .76), (.94, .51), (.90, .26),
             (.72, .06), (.81, -.30), (.77, -.62), (.54, -.89), (0, -1.02)]
    contour = right + [(-x, z) for x, z in right[-2:0:-1]]
    n = len(contour)
    rim = []
    for i in range(n):
        a, b, c, d = [contour[j % n] for j in range(i - 1, i + 3)]
        for k in range(8):
            t = k / 8
            rim.append(tuple(.5 * (2*q + (r-p)*t + (2*p-5*q+4*r-s)*t*t
                                    + (-p+3*q-3*r+s)*t**3) for p, q, r, s in zip(a,b,c,d)))
    verts = [_point(0, 0, .018)]
    faces = []
    for step in range(1, 17):
        start = len(verts)
        for i, (lon, lat) in enumerate(rim):
            verts.append(_point(lon * step / 16, lat * step / 16, .018))
            u, v = start + i, start + (i + 1) % len(rim)
            faces.append((0, v, u) if step == 1 else (u-len(rim), v-len(rim), v, u))
    _surface("Ivory bib", cream, verts, faces)


def _strap(leather):
    """Wrap a diagonal strap under the satchel and around the back."""
    verts, faces = [], []
    for i in range(128):
        lon = i * 2 * pi / 128
        lat = -.31 * sin(lon) - .15
        for dz in (-.056, .056):
            verts.append(_point(lon, lat + dz, .048))
        a, b = i * 2, (i * 2 + 2) % 256
        faces.append((a, b, b+1, a+1))
    _surface("Crossbody strap", leather, verts, faces)


def _cap(accent, ink, gold, cream):
    """Assemble a letter-badged courier cap in the parts collection."""
    tray = bpy.data.collections.new("Parts Tray")
    bpy.context.scene.collection.children.link(tray)
    root = _empty("Courier cap", (0, 0, 0), tray)
    _oval("Crown", accent, (0, 0, .045), (.88, .74, .42), (0, -.09, 0), parent=root)
    _oval("Cap band", ink, (0, -.02, -.135), (.79, .72, .18), parent=root)
    _oval("Peak", accent, (0, -.53, -.185), (.76, .53, .085), (.08, 0, 0), parent=root)
    _oval("Top button", gold, (.03, 0, .465), (.10, .095, .052), parent=root)
    _oval("Badge", gold, (0, -.731, .089), (.211, .048, .183), parent=root)
    _block("Letter", cream, (0, -.78, .089), (.129, .015, .075), .012, parent=root)
    for side in (-1, 1):
        _block("Fold", ink, (side*.059, -.798, .11), (.074, .005, .009),
               .004, (0, -side*.57, 0), parent=root)
    return root


def equip(hat_root, sockets, equipped, socket_name="head_top"):
    """Keep a single instance of the rigid prop across snaps and tray changes."""
    if socket_name not in SOCKET_TRANSFORMS or socket_name not in sockets:
        socket_name = "head_top"
    if equipped:
        hat_root.parent = sockets[socket_name]
        hat_root.matrix_parent_inverse = Matrix.Identity(4)
        loc, rot, scale = SOCKET_TRANSFORMS[socket_name]
        hat_root.location = loc
        hat_root.rotation_euler = rot
        hat_root.scale = scale
    else:
        hat_root.parent = None
        hat_root.location = (8, 0, 2.6)
        hat_root.rotation_euler = (0, 0, 0)
        hat_root.scale = (1, 1, 1)
    for obj in hat_root.children:
        obj.hide_render = not equipped
    bpy.context.view_layer.update()
    return socket_name


def apply_pose(root, pose_name="neutral"):
    """Non-destructively pose the courier silhouette at render time."""
    if pose_name not in POSES:
        pose_name = "neutral"
    flippers = {obj.name: obj for obj in root.children if obj.name in ("Flipper", "Flipper.001")}
    # Snapshot the rest A-pose lazily so cached checkpoints pose without cumulative drift.
    for flipper in flippers.values():
        if "rest_location" not in flipper:
            flipper["rest_location"] = tuple(flipper.location)
            flipper["rest_rotation"] = tuple(flipper.rotation_euler)

    if pose_name == "cheer":
        root.rotation_euler = (-.05, 0, .06)
        for name, flipper in flippers.items():
            rx, ry, rz = flipper["rest_location"]
            side = -1 if name == "Flipper" else 1
            flipper.location = (rx, ry, rz + 0.25)
            flipper.rotation_euler = (-0.32, -side * 2.1, 0)
    elif pose_name == "action":
        root.rotation_euler = (.09, -.05, -.14)
        for name, flipper in flippers.items():
            flipper.location = tuple(flipper["rest_location"])
            # Swing right flipper forward and left flipper back to clear the mailbag.
            flipper.rotation_euler = (-0.72, 0.42, -0.12) if name == "Flipper" else (0.48, -0.40, 0.08)
    else:
        root.rotation_euler = (0, 0, 0)
        for flipper in flippers.values():
            flipper.location = tuple(flipper["rest_location"])
            flipper.rotation_euler = tuple(flipper["rest_rotation"])

    bpy.context.view_layer.update()
    return pose_name


def build(palette):
    """Build the dense courier and return its bake source, cap root and socket map."""
    ink, cream, gold, accent, leather = (
        _paint(k, palette[k]) for k in ("ink", "cream", "orange", "accent", "leather"))
    eye = _paint("Obsidian", "#11142a", .22)
    white = _paint("Catchlight", "#ffffff", .19)
    pink = _paint("Blush", "#f18e81")
    body = _oval("Courier", ink, (0, 0, 1.7), (1.09, .89, 1.5), resolution=(128, 128))
    _bib(cream)
    for s in (-1, 1):
        _oval("Flipper", ink, (s*1.085, -.015, 1.47), (.23, .34, .73),
              (-.17, -s*.29, 0), (40, 24))
        _oval("Foot", gold, (s*.47, -.30, .19), (.398, .57, .19), (0, 0, s*.18))
        _oval("Eye", eye, (s*.374, -.794, 2.237), (.134, .08, .175),
              (-.20, 0, s*.29))
        _oval("Spark", white, (s*.374-.027, -.865, 2.297), (.046, .025, .046),
              resolution=(16, 10))
        _oval("Glint", white, (s*.374+.038, -.868, 2.211), (.019, .012, .019),
              resolution=(14, 8))
        _oval("Cheek", pink, _point(s*.575, .212, .023), (.134, .036, .063),
              (-.14, 0, s*.49))
    _oval("Bill", gold, (0, -.924, 2.04), (.214, .207, .118))
    _oval("Lower bill", gold, (0, -.92, 1.962), (.158, .174, .078))
    _strap(leather)
    _block("Mailbag", leather, (.713, -.714, 1.00), (.386, .138, .315), .115,
           (0, -.08, .48))
    _block("Flap", accent, (.794, -.838, 1.105), (.365, .052, .166), .050,
           (0, -.08, .48))
    _oval("Clasp", gold, (.832, -.906, .989), (.074, .038, .074), (0, 0, .48))
    sockets = {name: _empty(name, location, bpy.context.collection) for name, location in {
        "head_top": (0, 0, 3.11), "neck": (0, 0, 1.78),
        "hand_L": (1.275, -.12, .83), "hand_R": (-1.275, -.12, .83),
    }.items()}
    hat = _cap(accent, ink, gold, cream)
    equip(hat, sockets, False)
    return body, hat, sockets
