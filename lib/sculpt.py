"""Turn a cutout into a rounded, closed mesh and a sharp two-sided texture. No AI model is used.

The front comes from the picture. The hidden sides and back are a rule, not a guess at the
real character: every part is about as deep as it is wide, and the back repeats the large
color areas of the front without the face or small details.
"""
from __future__ import annotations

import numpy as np
from PIL import Image

from lib.body import Body, recognize

SUPERSAMPLE = 2
MARGIN = 4  # Empty grid cells around the figure.
DEPTH = 0.86  # Depth of a part compared with its width.
WIDE_PART = 0.13  # Parts wider than this share of the height get proportionally flatter.
BACK_DEPTH = 0.92
WIDE_FLATNESS = 0.36  # Profile power for wide parts. 0.5 is a ball; lower gives a flatter chest.
HEAD_DEPTH = 0.5  # Half depth of a round head compared with its width.
TORSO_DEPTH = 0.3
CUBE_HEAD = 0.46  # Half depth of a blocky head. The classic block figure has a cube head
BLOCK_BODY = 0.27  # and a body, arms and legs half as deep as the torso is wide.
BOX_EDGE = 0.8  # Edge softening of blocky parts, in grid cells.
FOLDS = 0.0035
# Depth along the body, seen from the side: 0 is the neck, 1 the hips, 2 the soles.
FRONT_PROFILE = ((0, 0.8), (0.3, 1.14), (0.65, 0.92), (0.85, 0.97), (1.0, 1.0), (1.2, 1.1), (1.46, 0.94),
                 (1.54, 1.0), (1.8, 0.84), (1.9, 0.95), (1.95, 1.8), (2.0, 1.9))
BACK_PROFILE = ((0, 0.85), (0.25, 1.08), (0.6, 0.86), (0.92, 1.2), (1.05, 1.15), (1.2, 1.0), (1.5, 0.86),
                (1.68, 1.18), (1.88, 0.82), (2.0, 0.95))
COLOR_PARTS = 8
RELIEF = 0.011  # Height of the relief between color areas, as a share of the figure height.
DETAIL_SIZE = 0.03  # Front details smaller than about this share are left off the back.
MIN_REACH = 0.02  # Share of the outline a color must cover to appear on the back.
EDGE_TRIM = 0.004  # Outline band replaced by cleaner inner colors, as a share of the image.


def nearest(cost: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return min over q of cost[q] + |p - q|^2 for every pixel p, and the row and column of q."""
    rows, cols = cost.shape
    first = np.empty_like(cost)
    first_row = np.empty(cost.shape, dtype=np.int32)
    span = np.arange(rows, dtype=cost.dtype)
    every_col = np.arange(cols)
    for r in range(rows):
        total = cost + ((span - r) ** 2)[:, None]
        best = total.argmin(axis=0)
        first_row[r] = best
        first[r] = total[best, every_col]
    out = np.empty_like(cost)
    out_row = np.empty(cost.shape, dtype=np.int32)
    out_col = np.empty(cost.shape, dtype=np.int32)
    span = np.arange(cols, dtype=cost.dtype)
    every_row = np.arange(rows)
    for c in range(cols):
        total = first + ((span - c) ** 2)[None, :]
        best = total.argmin(axis=1)
        out_col[:, c] = best
        out_row[:, c] = first_row[every_row, best]
        out[:, c] = total[every_row, best]
    return out, out_row, out_col


def blur(field: np.ndarray, sigma: float) -> np.ndarray:
    """Gaussian blur with edge padding. Extra trailing axes are blurred separately."""
    if sigma <= 0:
        return field
    radius = max(1, int(3 * sigma + 0.5))
    kernel = np.exp(-0.5 * (np.arange(-radius, radius + 1) / sigma) ** 2)
    kernel = (kernel / kernel.sum()).astype(field.dtype)
    for axis in (0, 1):
        pad = [(0, 0)] * field.ndim
        pad[axis] = (radius, radius)
        source = np.pad(field, pad, mode="edge")
        length = field.shape[axis]
        total = np.zeros_like(field)
        for i, weight in enumerate(kernel):
            total += weight * source.take(np.arange(i, i + length), axis=axis)
        field = total
    return field


def round_height(mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Return squared height and local part radius, in pixels.

    A ball is placed at every inside pixel, as large as the outline allows. The top surface of
    all balls is round in cross-section for heads and limbs alike. It is negative outside.
    """
    far = float(mask.shape[0] + mask.shape[1]) ** 2 * 4
    radius_sq, _, _ = nearest(np.where(mask, far, 0.0).astype(np.float32))
    radius = np.maximum(np.sqrt(radius_sq) - 0.5, 0.0)
    height, row, col = nearest(np.where(mask, -(radius ** 2), far).astype(np.float32))
    part = radius[row, col]
    # Keep the same steepness just outside the outline, so smoothing cannot pull it into a ridge.
    gap_sq, row, col = nearest(np.where(mask, 0.0, far).astype(np.float32))
    beyond = -2 * part[row, col] * (np.sqrt(gap_sq) - 0.5)
    return np.where(mask, -height, beyond), part[row, col]


def _half(field: np.ndarray) -> np.ndarray:
    """Average each supersampled block back to one grid cell."""
    s = SUPERSAMPLE
    return field.reshape(field.shape[0] // s, s, field.shape[1] // s, s).mean(axis=(1, 3))


def _color_relief(rgb: Image.Image, mask: np.ndarray, limit: float) -> np.ndarray:
    """Raise each color area with soft edges so clothes, hair and belts read as separate parts."""
    flat = rgb.quantize(COLOR_PARTS, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    index = np.asarray(flat)
    relief = np.zeros(mask.shape, dtype=np.float32)
    for color in range(COLOR_PARTS):
        area = mask & (index == color)
        if area.sum() < 12:
            continue
        height, _ = round_height(area)
        relief = np.where(area, np.sqrt(np.maximum(height, 0)), relief)
    return limit * np.tanh(relief / (2 * limit))


def surface_nets(field: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Extract the zero surface of a 3D field as vertices (index units) and outward quads."""
    inside = field < 0
    cells = tuple(n - 1 for n in field.shape)
    corners = [(i, j, k) for i in (0, 1) for j in (0, 1) for k in (0, 1)]

    def corner(array, offset):
        return array[tuple(slice(o, o + n) for o, n in zip(offset, cells))]

    count = sum(corner(inside, c).astype(np.int8) for c in corners)
    active = (count > 0) & (count < 8)
    where = np.nonzero(active)
    points = np.zeros((len(where[0]), 3))
    hits = np.zeros(len(where[0]))
    for a in corners:
        for axis in range(3):
            if a[axis]:
                continue
            b = tuple(1 if n == axis else a[n] for n in range(3))
            fa, fb = corner(field, a)[where], corner(field, b)[where]
            cross = (fa < 0) != (fb < 0)
            t = np.where(cross, fa / np.where(cross, fa - fb, 1), 0)
            for n in range(3):
                points[:, n] += cross * (a[n] + (t if n == axis else 0))
            hits += cross
    vertices = points / hits[:, None] + np.stack(where, axis=1)
    number = np.full(cells, -1, dtype=np.int64)
    number[where] = np.arange(len(vertices))

    quads = []
    for axis in range(3):
        u, v = (axis + 1) % 3, (axis + 2) % 3
        low = [slice(1, -1)] * 3
        high = [slice(1, -1)] * 3
        low[axis], high[axis] = slice(0, -1), slice(1, None)
        start, end = inside[tuple(low)], inside[tuple(high)]
        for leaving in (True, False):
            at = np.nonzero((start != end) & (start == leaving))
            base = [at[0] + 1, at[1] + 1, at[2] + 1]
            base[axis] = at[axis]
            ring = []
            for du, dv in ((1, 1), (0, 1), (0, 0), (1, 0)):
                cell = list(base)
                cell[u], cell[v] = base[u] - du, base[v] - dv
                ring.append(number[tuple(cell)])
            quads.append(np.stack(ring if leaving else ring[::-1], axis=1))
    return vertices, np.concatenate(quads)


def smooth(vertices: np.ndarray, quads: np.ndarray, passes: int) -> np.ndarray:
    """Remove grid ripples with alternating shrink and grow steps, which keep the volume."""
    a = quads.ravel()
    b = np.roll(quads, -1, axis=1).ravel()
    start, end = np.concatenate([a, b]), np.concatenate([b, a])
    degree = np.bincount(start, minlength=len(vertices))[:, None]
    for step in range(passes * 2):
        mean = np.stack([np.bincount(start, vertices[end, n], len(vertices)) for n in range(3)], axis=1)
        vertices = vertices + (0.5 if step % 2 == 0 else -0.52) * (mean / degree - vertices)
    return vertices


def _spread(rgb: np.ndarray, keep: np.ndarray) -> np.ndarray:
    """Fill every pixel outside `keep` with the nearest kept color."""
    far = float(sum(keep.shape)) ** 2 * 4
    _, row, col = nearest(np.where(keep, 0.0, far).astype(np.float32))
    return rgb[row, col]


def _plain_colors(rgb: np.ndarray, mask: np.ndarray, size: float) -> np.ndarray:
    """Keep large color areas such as clothes and hair, and drop faces and small details.

    Colors that never reach the outline, such as eyes, mouths and buckles, belong to the front only.
    """
    index = np.asarray(Image.fromarray(rgb).quantize(COLOR_PARTS, kmeans=3, dither=Image.Dither.NONE))
    outline = np.pad(mask, 1)
    outline = mask & ~(outline[:-2, 1:-1] & outline[2:, 1:-1] & outline[1:-1, :-2] & outline[1:-1, 2:])
    reach = np.bincount(index[outline], minlength=256) / max(1, outline.sum())
    votes, colors = [], []
    for color in range(COLOR_PARTS):
        area = mask & (index == color) & (reach[color] > MIN_REACH)
        votes.append(blur(area.astype(np.float32), size))
        colors.append(rgb[area].mean(axis=0) if area.any() else np.zeros(3))
    plain = np.asarray(colors, dtype=np.float32)[np.argmax(votes, axis=0)]
    return blur(_spread(plain, mask), 1.0)


def build_texture(cutout: Image.Image) -> Image.Image:
    """Return a double-width image: the untouched front on the left, plain back colors on the right."""
    width, height = cutout.size
    pixels = np.asarray(cutout.convert("RGBA"))
    rgb, mask = pixels[..., :3], pixels[..., 3] >= 128
    # Clean and extend the outline at reduced size; the inside keeps its original pixels.
    scale = min(1.0, 512 / max(width, height))
    small_size = (max(2, round(width * scale)), max(2, round(height * scale)))
    small_rgb = np.asarray(Image.fromarray(rgb).resize(small_size, Image.Resampling.BOX))
    small_mask = np.asarray(Image.fromarray(mask).resize(small_size, Image.Resampling.NEAREST))
    padded = np.pad(small_mask, 1)
    far = float(sum(padded.shape)) ** 2 * 4
    depth = np.sqrt(nearest(np.where(padded, far, 0.0).astype(np.float32))[0])[1:-1, 1:-1]
    trim = max(1.5, EDGE_TRIM * max(small_size))
    inner = depth > trim
    if not inner.any():
        inner = small_mask if small_mask.any() else np.ones_like(small_mask)
    extended = _spread(small_rgb, inner)

    back = _plain_colors(extended, inner, max(small_size) * DETAIL_SIZE)

    def full(array):
        image = Image.fromarray(np.clip(array, 0, 255).astype(np.uint8))
        return np.asarray(image.resize((width, height), Image.Resampling.BICUBIC))

    keep = np.asarray(Image.fromarray(inner).resize((width, height), Image.Resampling.NEAREST))
    front = np.where(keep[..., None], rgb, full(extended))
    return Image.fromarray(np.concatenate([front, full(back)], axis=1))


def _round_part(mask: np.ndarray, grid: int, depth: float, limit: float | None = None):
    """Return the squared height, the depth ratio and the part radius of a rounded part, in cells."""
    squared, radius = round_height(mask)
    squared = _half(blur(squared, 1.6 * SUPERSAMPLE)) / SUPERSAMPLE ** 2
    radius = _half(blur(radius, 0.02 * grid * SUPERSAMPLE)) / SUPERSAMPLE
    if limit is None:
        ratio = DEPTH * np.sqrt(np.minimum(1.0, WIDE_PART * grid / np.maximum(radius, 1e-3)))
        wideness = np.clip(radius / (WIDE_PART * grid), 0, 1)
    else:
        ratio = np.minimum(1.0, limit / np.maximum(radius, 1e-3))
        wideness = np.clip((radius / limit - 1) * 2, 0, 1)
    # Wide parts such as a torso get a fuller, flatter profile than round limbs.
    power = 0.5 + (WIDE_FLATNESS - 0.5) * wideness ** 2
    fill = np.clip(squared / np.maximum(radius, 1) ** 2, 1e-3, 1)
    return squared, depth * ratio * fill ** (power - 0.5)


def _round_field(squared, ratio, relief, front, back, y) -> np.ndarray:
    """Return an approximate signed distance to a rounded part. `front` and `back` scale its depth."""
    top = ratio * np.sqrt(np.maximum(squared, 0.25))
    near = ratio * front * (1 + relief / np.maximum(top * front, 1.0))
    far = ratio * back
    shape = np.where(y < 0, near[..., None], far[..., None]).astype(np.float32)
    field = (y / shape) ** 2 - squared[..., None]
    slope_r, slope_c = np.gradient(squared)
    slope = np.sqrt((2 * y / shape ** 2) ** 2 + (slope_r ** 2 + slope_c ** 2)[..., None])
    return (field / np.maximum(slope, 0.5)).astype(np.float32)


def _box_field(mask: np.ndarray, half_depth: float, relief: np.ndarray, y) -> np.ndarray:
    """Return the signed distance to a part with flat faces and slightly softened edges."""
    far = float(sum(mask.shape)) ** 2 * 4
    outside = np.sqrt(nearest(np.where(mask, 0.0, far).astype(np.float32))[0])
    inside = np.sqrt(nearest(np.where(mask, far, 0.0).astype(np.float32))[0])
    edge = _half(blur(outside - inside, 0.5 * SUPERSAMPLE)) / SUPERSAMPLE + BOX_EDGE
    face = np.where(y < 0, -y - (half_depth + relief)[..., None], y - half_depth) + BOX_EDGE
    edge = np.broadcast_to(edge[..., None], face.shape)
    corner = np.hypot(np.maximum(edge, 0), np.maximum(face, 0))
    return (corner + np.minimum(np.maximum(edge, face), 0) - BOX_EDGE).astype(np.float32)


def _join(a: np.ndarray, b: np.ndarray, soft: float) -> np.ndarray:
    """Merge two distance fields with a soft crease."""
    if soft <= 0:
        return np.minimum(a, b)
    mix = np.clip(0.5 + 0.5 * (b - a) / soft, 0, 1)
    return b + (a - b) * mix - soft * mix * (1 - mix)


def _side_profile(points, body: Body, rows: int) -> np.ndarray:
    """Turn (position, depth) pairs into one depth factor per mask row.

    Positions run from 0 at the neck to 1 at the hips and 2 at the soles.
    """
    row = np.arange(rows)
    place = np.interp(row, [body.neck, body.crotch, body.bottom], [0, 1, 2])
    return np.interp(place, *zip(*points)).astype(np.float32)


def _fold_relief(rgb: np.ndarray, mask: np.ndarray, limit: float) -> np.ndarray:
    """Read painted folds and creases as shallow bumps: lighter is higher."""
    light = rgb.astype(np.float32) @ np.array([0.299, 0.587, 0.114], dtype=np.float32) / 255
    weight = mask.astype(np.float32)
    size = mask.shape[0]
    fine = blur(light * weight, size * 0.004) / np.maximum(blur(weight, size * 0.004), 1e-3)
    broad = blur(light * weight, size * 0.02) / np.maximum(blur(weight, size * 0.02), 1e-3)
    return limit * np.tanh((fine - broad) / 0.08) * weight


def _body_field(mask, body: Body, relief, grid: int, depth: float, y) -> np.ndarray:
    """Build a figure from separate parts, so arms, head and torso get their own depth."""
    rows, cols = np.indices(mask.shape)
    overlap = max(2, round(grid * SUPERSAMPLE * 0.02))
    head = mask & (rows < body.neck + overlap)
    trunk_width = body.width / SUPERSAMPLE
    if body.kind == "blocky":
        head = mask & (rows < body.neck)
        cube = _box_field(head, depth * CUBE_HEAD * body.head_width / SUPERSAMPLE, relief, y)
        return _join(cube, _box_field(mask & ~head, depth * BLOCK_BODY * trunk_width, relief, y), 0)

    margin = overlap // 2
    lower = mask & (rows >= body.neck - overlap)
    trunk = lower & (cols >= body.left - margin) & (cols < body.right + margin)
    # Hands can hang below the hips, but shoes that stick out belong to the legs.
    feet = rows > body.bottom - (body.bottom - body.crotch) * 0.25
    trunk |= lower & feet
    arms = lower & ~feet & ((cols < body.left + margin) | (cols >= body.right - margin))
    # Ignore slivers: they are the edge of the torso, not an arm.
    arms &= ~trunk | (np.abs(cols - (body.left + body.right) / 2) > body.width / 2 - margin)

    chest = _half(np.repeat(_side_profile(FRONT_PROFILE, body, mask.shape[0])[:, None], mask.shape[1], axis=1))
    spine = _half(np.repeat(_side_profile(BACK_PROFILE, body, mask.shape[0])[:, None], mask.shape[1], axis=1))
    level = np.ones_like(chest)
    squared, ratio = _round_part(trunk, grid, depth, TORSO_DEPTH * trunk_width)
    field = _round_field(squared, ratio, relief, chest, spine, y)
    for part, limit in ((head, HEAD_DEPTH * body.head_width / SUPERSAMPLE), (arms, TORSO_DEPTH * trunk_width)):
        if part.sum() > 0.004 * mask.sum():
            squared, ratio = _round_part(part, grid, depth, limit)
            field = _join(field, _round_field(squared, ratio, relief, level, level, y), 0.012 * grid)
    return field


def build_mesh(
    cutout: Image.Image, grid: int, height: float, depth: float = 1.0, body_type: str = "auto"
) -> tuple[np.ndarray, np.ndarray, np.ndarray, str]:
    """Return vertices (+Z up, -Y front), quads, per-corner UVs and the body type that was used."""
    scale = grid / max(cutout.size)
    cols, rows = (max(3, round(n * scale)) for n in cutout.size)
    fine_size = (cols * SUPERSAMPLE, rows * SUPERSAMPLE)
    pad = MARGIN * SUPERSAMPLE
    mask = np.asarray(cutout.getchannel("A").resize(fine_size, Image.Resampling.BOX)) >= 128
    mask = np.pad(mask, pad)
    rgb = np.pad(np.asarray(cutout.convert("RGB").resize(fine_size, Image.Resampling.BOX)),
                 ((pad, pad), (pad, pad), (0, 0)), mode="edge")
    body = recognize(mask, body_type)
    kind = body.kind if body else "round"

    relief = _color_relief(Image.fromarray(rgb), mask, RELIEF * grid * SUPERSAMPLE)
    if kind == "human":
        relief = relief + _fold_relief(rgb, mask, FOLDS * grid * SUPERSAMPLE)
    relief = _half(blur(relief, 0.8 * SUPERSAMPLE)) / SUPERSAMPLE

    half = int(np.ceil(0.36 * depth * grid * min(1.4, max(1.0, mask.shape[1] / mask.shape[0])))) + 4
    y = np.arange(-half, half + 1, dtype=np.float32)[None, None, :]
    if body:
        field = _body_field(mask, body, relief, grid, depth, y)
    else:
        squared, ratio = _round_part(mask, grid, depth)
        level = np.ones_like(squared)
        field = _round_field(squared, ratio, relief, level, level * BACK_DEPTH, y)
    # Close the surface even if an unusual shape reaches the edge of the volume.
    field[..., 0] = field[..., -1] = 1.0
    vertices, quads = surface_nets(field)
    vertices = smooth(vertices, quads, 1 if kind == "blocky" else 4)

    row, col, side = vertices[:, 0] - MARGIN + 0.5, vertices[:, 1] - MARGIN + 0.5, vertices[:, 2] - half
    u, v = np.clip(col / cols, 0, 1), np.clip(row / rows, 0, 1)
    is_back = side[quads].mean(axis=1) > 0
    # Half a pixel of space on each side stops the two halves bleeding into each other.
    inset = 0.5 / cutout.width
    u = np.clip(u, inset, 1 - inset)[quads] / 2 + 0.5 * is_back[:, None]
    uvs = np.stack([u, 1 - v[quads]], axis=-1)

    world = np.stack([col, side, -row], axis=1)
    world -= (world.min(axis=0) + world.max(axis=0)) / 2
    world[:, 2] -= world[:, 2].min()
    world *= height / world[:, 2].max()
    # Rows count downwards, so the axis swap above mirrors the winding.
    return world, quads[:, ::-1], uvs[:, ::-1], kind
