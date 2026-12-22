"""Build a textured model from separate parts and up to three drawings (front, side, back).

Nothing here is specific to one picture. A case supplies centers, color samples and part outlines;
this module separates materials, repairs hidden areas, shapes the parts and paints them.
Coordinates are picture pixels: X right, Y down, Z toward the viewer.
"""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
from scipy.interpolate import PchipInterpolator
from scipy.ndimage import distance_transform_edt, gaussian_filter1d, map_coordinates
from scipy.spatial import cKDTree

from .sculpt import smooth, surface_nets

PAPER = 232  # Pixels at least this bright in every channel count as background.
INK = 46  # Pixels at most this bright are drawn lines and take the material beside them.
GAP_SHARE = 0.004  # Enclosed white larger than this share of the figure is a gap, not a detail.
MIRROR_REACH = 14  # Drawn texture continues this many pixels into an area without usable pixels.
LID_LINE = 1.0  # Thickness of the drawn upper eyelid, in picture pixels.
LID_COLOR = (26, 28, 40)
SNAP_REACH = 11  # A part edge this close to the drawn outline, in pixels, moves onto it.
FINE_INK = 0.035  # Ink is never thicker than this share of a part's middle dimension.
CREASE = (0.9, 1.9)  # Limbs this close, in pixels, get full ink or none between them in drawn styles.
INK_COLOR = (22, 24, 34)
SPECK = 160  # Smaller color islands, in pixels, join the material around them.
LAB_WEIGHT = np.float32([0.55, 1.6, 1.6])  # Hue separates materials better than brightness does.
PADDING = 3
ATLAS_WIDTH = 8192


def curve(at, known, values):
    """Interpolate smoothly without overshooting, holding the end values outside the range."""
    return PchipInterpolator(known, values)(np.clip(at, known[0], known[-1]))


def figure_mask(picture: np.ndarray) -> np.ndarray:
    """Separate the figure from white paper, keeping white details such as eyes, teeth and buttons.

    Paper reaches the picture border. White enclosed by the figure is a detail when it is small, and
    a see-through gap, such as the one inside a bent arm, when it is large.
    """
    paper = (picture.min(2) >= PAPER).astype(np.uint8)
    count, area, stats, _ = cv2.connectedComponentsWithStats(paper, connectivity=4)
    border = set(np.concatenate([area[0], area[-1], area[:, 0], area[:, -1]]).tolist())
    limit = GAP_SHARE * float((paper == 0).sum())
    outside = [n for n in range(1, count) if n in border or stats[n, 4] > limit]
    return ~np.isin(area, outside) | (paper == 0)


def ink_width(picture: np.ndarray, figure: np.ndarray) -> float:
    """Thickness of the drawn outline in pixels, or 0 for artwork without one."""
    depth, value = distance_transform_edt(figure), picture.max(2)
    band = [value[(depth > d) & (depth <= d + 1)] for d in range(9)]
    if not all(len(part) for part in band):
        return 0.0
    median = [float(np.median(part)) for part in band]
    # The first pixel is blended with the paper, so a line shows from the second one inward.
    lines = [d for d in range(1, 6) if median[d] < 0.6 * median[8]]
    return float(max(lines) + 1) if lines and lines[0] == 1 else 0.0


def enlarge(picture: np.ndarray, scale: int) -> np.ndarray:
    """Enlarge drawn artwork: remove compression noise first, then tighten the soft edges."""
    calm = cv2.fastNlMeansDenoisingColored(picture, None, 3, 3, 5, 15)
    flat = cv2.pyrMeanShiftFiltering(calm, 3, 13, maxLevel=0)  # Merge smudges into even tones, keep lines.
    big = cv2.resize(flat, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC).astype(np.float32)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (scale + 1, scale + 1))
    low, high = cv2.erode(big, kernel), cv2.dilate(big, kernel)
    sharp = big + 1.6 * (big - cv2.GaussianBlur(big, (0, 0), scale * 0.6))
    # Staying between the local extremes sharpens without pale halos around the ink.
    return np.clip(np.clip(sharp, low, high), 0, 255).astype(np.uint8)


def split_materials(picture: np.ndarray, figure: np.ndarray, samples: dict, spread: int = 4) -> dict:
    """Label every figure pixel with the material whose sampled colors are closest.

    `samples` maps a material to (x, y) points. Several points, including shadowed ones, make one
    material robust to shading, so no color thresholds need tuning per picture.
    """
    flat = cv2.bilateralFilter(picture, 7, 30, 5)
    lab = cv2.cvtColor(flat, cv2.COLOR_BGR2LAB).astype(np.float32) * LAB_WEIGHT
    cost = []
    for points in samples.values():
        patches = [lab[max(y - spread, 0):y + spread + 1, max(x - spread, 0):x + spread + 1] for x, y in points]
        colors = [np.median(patch.reshape(-1, 3), 0) for patch in patches]
        cost.append(np.min([((lab - color) ** 2).sum(2) for color in colors], 0))
    label = np.argmin(cost, 0)
    lines = (picture.max(2) < INK) | (np.min(cost, 0) > 1100)
    solid = np.zeros(label.shape, bool)
    for index in range(len(cost)):
        area = ((label == index) & figure & ~lines).astype(np.uint8)
        solid |= cv2.morphologyEx(area, cv2.MORPH_OPEN, np.ones((3, 3))) > 0
    label = _take_nearest(label, solid)
    for index in range(len(cost)):
        area = ((label == index) & figure).astype(np.uint8)
        count, island, stats, _ = cv2.connectedComponentsWithStats(area, connectivity=8)
        small = np.isin(island, [n for n in range(1, count) if stats[n, 4] < SPECK])
        if small.any():
            label = np.where(small, _take_nearest(label, ~small & figure), label)
    return {name: (label == index) & figure for index, name in enumerate(samples)}


def _take_nearest(values: np.ndarray, valid: np.ndarray) -> np.ndarray:
    _, index = distance_transform_edt(~valid, return_indices=True)
    return values[index[0], index[1]]


def _wide_blur(image: np.ndarray, sigma: float) -> np.ndarray:
    """Blur at reduced size when the result is too smooth to show the difference."""
    step = max(1, int(sigma // 4))
    if step == 1:
        return cv2.GaussianBlur(image, (0, 0), sigma)
    height, width = image.shape[:2]
    small = cv2.resize(image, (max(1, width // step), max(1, height // step)), interpolation=cv2.INTER_AREA)
    return cv2.resize(cv2.GaussianBlur(small, (0, 0), sigma / step), (width, height), interpolation=cv2.INTER_LINEAR)


class Sheet:
    """One picture holding the available views, prepared for clean sampling."""

    def __init__(self, picture: np.ndarray, upscale: int = 4):
        self.picture, self.upscale = picture, upscale
        self.figure = figure_mask(picture)
        # Thin strokes such as body hair and whiskers do not define the shape.
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
        self.shape = cv2.morphologyEx(self.figure.astype(np.uint8), cv2.MORPH_OPEN, kernel) > 0
        self.big = enlarge(picture, upscale)
        # Parts shrink by the ink width, so an added outline ends where the drawn one does.
        self.ink = ink_width(picture, self.figure)

    def clean(self, valid: np.ndarray, trim: float = 2.6, gap: float = 1.6, strokes: bool = False):
        """Return the picture with everything outside `valid` replaced by nearby plain color.

        The outline is trimmed so it cannot smear along the sides, and ink never feeds the fill.
        With `strokes`, for hair and fur, the drawn texture continues into the gaps instead.
        """
        scale, color = self.upscale, self.picture.astype(np.float32)
        ok = (distance_transform_edt(self.figure) > trim) & (distance_transform_edt(valid) > gap)
        use = (ok & (self.picture.max(2) > 70)).astype(np.float32)
        if use.sum() < 40:
            use = ok.astype(np.float32)
        fill, have = np.zeros_like(color), np.zeros(ok.shape, np.float32)
        for sigma in (3, 8, 20, 50, 120):
            weight = _wide_blur(use, sigma)
            mean = _wide_blur(color * use[..., None], sigma) / (weight[..., None] + 1e-9)
            gain = np.clip(weight * 12, 0, 1) * (1 - have)
            fill += mean * gain[..., None]
            have += gain
        fill += (color[ok].mean(0) if ok.any() else 128) * (1 - have)[..., None]
        fill = cv2.resize(fill, None, fx=scale, fy=scale)
        okay = (cv2.resize(ok.astype(np.float32), None, fx=scale, fy=scale) > 0.5).astype(np.float32)
        if strokes and ok.any():
            fill = self._continue(fill, okay > 0)
        soft = np.clip(cv2.GaussianBlur(okay, (0, 0), 2.5)[..., None] * 2 - 1, 0, 1)
        return (self.big * soft + fill * (1 - soft)).astype(np.float32), cv2.GaussianBlur(okay, (0, 0), 5)

    def _continue(self, fill: np.ndarray, okay: np.ndarray) -> np.ndarray:
        """Mirror the drawing across the edge of the usable area, so strokes carry on into the gap."""
        height, width = okay.shape
        distance, near = distance_transform_edt(~okay, return_indices=True)
        row, column = np.indices(okay.shape)
        across = (np.clip(2 * near[0] - row, 0, height - 1), np.clip(2 * near[1] - column, 0, width - 1))
        reach = MIRROR_REACH * self.upscale
        weight = np.clip(2 - distance / reach, 0, 1) * okay[across]
        weight = cv2.GaussianBlur(weight.astype(np.float32), (0, 0), 1.5)[..., None]
        return fill * (1 - weight) + self.big[across] * weight

    def sample(self, image: np.ndarray, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        shift = (self.upscale - 1) / 2
        at = [(v * self.upscale + shift).astype(np.float32) for v in (x, y)]
        return cv2.remap(image, at[0], at[1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def _power(value, exponent):
    return np.sign(value) * np.abs(value) ** (2 / exponent)


def loft(rows, count: int, around: int, exponent: float = 2.0) -> np.ndarray:
    """Stack rounded cross-sections. Rows are (y, center x, half width, center z, half depth)."""
    table = np.array(rows, float)
    y = np.linspace(table[0, 0], table[-1, 0], count)
    cx, width, cz, depth = (PchipInterpolator(table[:, 0], table[:, k])(y)[:, None] for k in range(1, 5))
    turn = np.arange(around) * 2 * np.pi / around
    x = cx + width * _power(np.cos(turn), exponent)
    z = cz + depth * _power(np.sin(turn), exponent)
    return np.stack([x, y[:, None] * np.ones(around), z], -1)


def tube(path, count: int, around: int) -> np.ndarray:
    """Round tube with a closed tip along (x, y, z, radius) points: fingers, hair locks, handles."""
    points = np.array(path, float)
    length = np.r_[0, np.cumsum(np.linalg.norm(np.diff(points[:, :3], axis=0), axis=1))]
    at = np.linspace(0, length[-1], count)
    spine = np.stack([PchipInterpolator(length, points[:, k])(at) for k in range(4)], 1)
    ahead = np.gradient(spine[:, :3], axis=0)
    ahead /= np.linalg.norm(ahead, axis=1)[:, None]
    side = np.cross(ahead, [0, 0, 1.0])
    flat = np.linalg.norm(side, axis=1) < 0.2
    side[flat] = np.cross(ahead[flat], [1.0, 0, 0])
    side /= np.linalg.norm(side, axis=1)[:, None]
    up = np.cross(ahead, side)
    turn = np.arange(around) * 2 * np.pi / around
    tip = np.clip((np.arange(count) - (count - 4)) / 3.2, 0, 1)
    radius = (spine[:, 3] * np.sqrt(np.clip(1 - tip ** 2, 0.05, 1)))[:, None, None]
    ring = np.cos(turn)[None, :, None] * side[:, None] + np.sin(turn)[None, :, None] * up[:, None]
    return spine[:, None, :3] + radius * ring


def locks(surface, region, flow, length, radius, spacing, wave=2.0, lift=3.0, seed=1) -> list:
    """Grow wavy, pointed clumps of hair or fur over a surface grid.

    `region` marks the grid points that carry hair and `flow` maps a point to its combing direction.
    Each lock hugs the surface, ripples sideways by `wave` pixels and lifts its tip by `lift` pixels.
    """
    rng = np.random.default_rng(seed)
    normal = np.cross(np.roll(surface, -1, 1) - np.roll(surface, 1, 1), np.gradient(surface, axis=0))
    if (normal * (surface - surface.mean((0, 1)))).sum() < 0:
        normal = -normal
    points, normal = surface.reshape(-1, 3), normal.reshape(-1, 3)
    normal = normal / (np.linalg.norm(normal, axis=1, keepdims=True) + 1e-9)
    tree, roots, grown = cKDTree(points), [], []
    for root in rng.permutation(points[region.reshape(-1)]):
        if all(np.linalg.norm(root - other) > spacing for other in roots):
            roots.append(root)
    steps = 9
    for root in roots:
        size, reach = rng.uniform(0.8, 1.2) * radius, rng.uniform(0.8, 1.25) * length
        phase, at, path = rng.uniform(0, 2 * np.pi), root, []
        for step in range(steps):
            t = step / (steps - 1)
            _, near = tree.query(at, k=6)
            up = normal[near].mean(0)
            up /= np.linalg.norm(up)
            ahead = np.array(flow(at), float)
            ahead -= up * (ahead @ up)
            ahead /= np.linalg.norm(ahead) + 1e-9
            side = np.cross(up, ahead)
            thick = size * np.interp(t, [0, 0.3, 0.7, 1], [0.6, 1, 0.75, 0.06])
            ripple = wave * np.sin(phase + 1.6 * np.pi * t) * min(1, 3 * t)
            path.append([*(at + up * (lift * t ** 2 - 0.35 * thick) + side * ripple), thick])
            at = at + ahead * reach / (steps - 1)
            at = at - up * ((at - points[tree.query(at)[1]]) @ up)
        grown.append(np.array(path))
    return grown


def melt(bones, blend: float = 3.0, step: float = 0.7, gap: float = 0.8):
    """Merge tapered bones into one smooth surface: hands, paws, hooves, branching horns.

    Each bone is (start, end, start radius, end radius, group) and may add a stretch (x, y, z) that
    makes it narrower along an axis. Bones of one group merge broadly. Group 0 is the body that
    all limbs grow from; two other groups, such as neighboring fingers, always stay `gap` apart,
    however thick they are. Returns points, quads and each point's distance to the neighboring
    limb, so drawn styles can put a thin inner line there.
    """
    ends = np.array([[*bone[0], bone[2]] for bone in bones] + [[*bone[1], bone[3]] for bone in bones], float)
    low = (ends[:, :3] - ends[:, 3:]).min(0) - 3 * step - blend / 4
    high = (ends[:, :3] + ends[:, 3:]).max(0) + 3 * step + blend / 4
    at = np.stack(np.meshgrid(*[np.arange(a, b, step) for a, b in zip(low, high)], indexing="ij"), -1)
    groups = {}
    for start, end, first, last, group, *stretch in bones:
        stretch = np.array(stretch[0] if stretch else (1.0, 1.0, 1.0))
        start, along = np.array(start, float) * stretch, np.subtract(end, start) * stretch
        spot = at * stretch
        t = np.clip(((spot - start) @ along) / max(along @ along, 1e-9), 0, 1)
        away = spot - start - t[..., None] * along
        length = np.linalg.norm(away, axis=-1)
        # Dividing by the slope turns stretched lengths back into real pixels, so gaps keep their width.
        slope = np.linalg.norm(away * stretch, axis=-1) / np.maximum(length, 1e-9)
        field = (length - (first + t * (last - first))) / np.maximum(slope, 1.0)
        groups[group] = _soft_union(groups[group], field, blend) if group in groups else field
    base = groups.pop(0)
    merged, nearest, second = base, np.full(base.shape, 99.0), np.full(base.shape, 99.0)
    for field in groups.values():
        merged = np.minimum(merged, _soft_union(base, field, blend))
        second = np.minimum(second, np.maximum(nearest, field))
        nearest = np.minimum(nearest, field)
    # Keep limbs apart, fading out where they grow from the body.
    gap = max(gap, 1.6 * step)  # A gap thinner than the grid would close again.
    cut = np.where((base > 0) & (second < 99), (gap * np.clip(base / blend - 0.3, 0, 1) - second + nearest) / 2, -99.0)
    vertices, quads = surface_nets(np.maximum(merged, cut))
    space = map_coordinates(np.where(base > 0.3 * blend, second, 99.0), vertices.T, order=1)
    return smooth(vertices, quads, 4) * step + low, quads, space


def _soft_union(a, b, blend):
    mix = np.maximum(blend - np.abs(a - b), 0) / blend
    return np.minimum(a, b) - mix ** 2 * blend / 4


def mirror(grid: np.ndarray) -> np.ndarray:
    return grid * np.array([-1.0, 1.0, 1.0])


def _inside_opening(points: np.ndarray, opening, grow: float = 0.0) -> np.ndarray:
    """Almond shape between the eye corners, fuller at the upper lid."""
    (left, right), (top, bottom) = opening
    middle = top + 0.62 * (bottom - top)
    across = np.clip((points[..., 0] - (left + right) / 2) / ((right - left) / 2), -1, 1)
    bow = 1 - across ** 2
    y = points[..., 1]
    reach = (points[..., 0] > left - 2 * grow) & (points[..., 0] < right + 2 * grow)
    return reach & (y > middle - (middle - top) * bow ** 0.75 - grow) & (y < middle + (bottom - middle) * bow)


class Model:
    """Collects painted parts and writes one mesh with one texture.

    `centers` holds the x of the body axis in the front, side and back drawings. The side drawing
    faces left. `regions` maps a material name to its valid pixels in each of the three drawings.
    """

    def __init__(self, sheet: Sheet, centers, regions: dict, density: float = 3.0, strokes=()):
        self.sheet, self.centers, self.regions, self.density = sheet, centers, regions, density
        self.strokes = set(strokes)  # Hairy materials.
        self.parts, self.tiles, self.names, self.openings, self.inks, self._views = [], [], [], [], {}, {}

    def _view(self, material: str, index: int):
        key = (material, index)
        if key not in self._views:
            self._views[key] = self.sheet.clean(
                self.regions[material][index], trim=3.6 if material in self.strokes else 2.6, strokes=material in self.strokes)
        return self._views[key]

    def _inset(self, grid, normal, name):
        # Smoothed directions keep small shapes such as a nose tip from folding over themselves.
        # Small parts get finer ink, so fingers and hair locks keep their thickness.
        ink = min(self.sheet.ink, FINE_INK * sorted(np.ptp(grid.reshape(-1, 3), axis=0))[1])
        self.inks[name] = ink
        smooth = gaussian_filter1d(gaussian_filter1d(normal, 3, axis=0), 3, axis=1, mode="wrap")
        return grid - smooth / (np.linalg.norm(smooth, axis=2, keepdims=True) + 1e-9) * ink

    def fit(self, grid, closed=True, front=True, side=True):
        """Move the left, right, front and back edges of every row onto the drawn outline.

        Only edges with paper right beside them move, so an arm in front of the body changes nothing.
        """
        grid = np.array(grid, float)
        for axis, use, center, sign in ((0, front, self.centers[0], 1), (2, side, self.centers[1], -1)):
            if not use:
                continue
            value = grid[..., axis]
            middle = (value.max(1) + value.min(1)) / 2 if closed else np.zeros(len(grid))
            for direction in (1, -1):
                column = np.argmax(value * direction, 1)
                edge = value[np.arange(len(grid)), column]
                y = grid[np.arange(len(grid)), column, 1]
                shift = np.array([self._outline_gap(center + sign * e, v, sign * direction) for e, v in zip(edge, y)])
                known = np.isfinite(shift)
                gain = gaussian_filter1d(np.where(known, shift, 0) * 1.0, 1.2) / (gaussian_filter1d(known * 1.0, 1.2) + 0.05)
                factor = 1 + direction * gain / np.maximum(np.abs(edge - middle), 1.0)
                half = (value - middle[:, None]) * direction > 0
                value = np.where(half, middle[:, None] + (value - middle[:, None]) * factor[:, None], value)
            grid[..., axis] = value
        return grid

    def _outline_gap(self, x, y, direction):
        """Signed distance outward from (x, y) to the drawn outline, or NaN when there is none near."""
        figure = self.sheet.shape
        row = figure[int(np.clip(round(y), 0, len(figure) - 1))]
        steps = np.arange(-SNAP_REACH, SNAP_REACH + 1)
        at = np.clip(np.round(x + direction * steps).astype(int), 0, len(row) - 2)
        inside = row[at]
        edges = np.nonzero(inside[:-1] & ~inside[1:])[0]
        if not len(edges) or not inside[max(edges[0] - 2, 0):edges[0] + 1].all():
            return np.nan
        best = edges[np.argmin(np.abs(steps[edges] + 0.5))]
        return steps[best] + 0.5

    def _normals(self, grid, closed, lining):
        if closed:
            across = np.roll(grid, -1, 1) - np.roll(grid, 1, 1)
        else:
            across = np.gradient(grid, axis=1)
        normal = np.cross(across, np.gradient(grid, axis=0))
        normal /= np.linalg.norm(normal, axis=2, keepdims=True) + 1e-9
        # Outward is away from the ring center, or from the body axis for open cloth.
        if closed:
            outward = grid - grid.mean(1, keepdims=True)
        else:
            outward = np.stack([grid[..., 0], 0 * grid[..., 0], grid[..., 2] + 10], -1)
        flipped = bool((outward * normal).sum() < 0)
        return (-normal if flipped != lining else normal), flipped != lining

    def _facing(self, points, normal, bias, face):
        """How strongly each drawing paints each texel, and where it is sampled."""
        cx, cs, cb = self.centers
        x, y, z = points[..., 0], points[..., 1], points[..., 2]
        where = [(x + cx, y), (cs - z, y), (cb - x, y)]
        if face is None:
            facing = [np.maximum(normal[..., 2], 0), np.abs(normal[..., 0]), np.maximum(-normal[..., 2], 0)]
            return [(f * b) ** 12 + 1e-7 for f, b in zip(facing, bias)], where
        # Two drawings of a face never line up, so switch once, at the hairline, instead of blending.
        # `track` pairs depths with side-drawing columns, so the hairline and ear land on the model's.
        depth, column = np.array(sorted(face["track"]), float).T
        tracked = np.interp(z, depth, column) - np.maximum(z - depth[-1], 0)
        top, bottom = face["release"]  # Below the ear the outlines already agree.
        keep = np.clip((bottom - y) / (bottom - top), 0, 1)
        where[1] = (tracked * keep + (cs - z) * (1 - keep), y)
        turned = np.abs(x) / np.maximum(np.abs(x).max(1, keepdims=True), 1)
        front = np.where(z > 0, 1 / (1 + np.exp((turned - np.interp(y, *np.array(face["seam"], float).T)) / 0.02)), 0)
        behind = 1 / (1 + np.exp((z - face["back"]) / 2.0))
        return [(w + 1e-3) ** 2 for w in (front * (1 - behind), (1 - front) * (1 - behind), behind)], where

    def add(self, grid, material, closed=True, relief=1.0, lining=False, tint=1.0, bias=(1.5, 1.0, 1.0), face=None, density=None, name=None):
        """Paint a grid of points (rows x columns) and lift its drawn folds slightly off the surface.

        Use `relief` for cloth and hair only. On a face it turns shading and scars into lumps.
        """
        density = density or self.density
        grid = np.asarray(grid, float)
        normal, flipped = self._normals(grid, closed, lining)
        if closed:
            grid = self._inset(grid, normal, name or material)
        if closed:
            grid, normal = (np.concatenate([a, a[:, :1]], 1) for a in (grid, normal))
        rows, columns = grid.shape[:2]
        height = int(np.linalg.norm(np.diff(grid, axis=0), axis=2).sum(0).max() * density) + 4
        width = int(np.linalg.norm(np.diff(grid, axis=1), axis=2).sum(1).max() * density) + 4
        at = np.meshgrid(np.linspace(0, rows - 1, height), np.linspace(0, columns - 1, width), indexing="ij")
        points, facing = (np.stack([map_coordinates(a[..., k], at, order=1) for k in range(3)], -1) for a in (grid, normal))
        facing /= np.linalg.norm(facing, axis=2, keepdims=True) + 1e-9
        weights, where = self._facing(points, facing, bias, face)
        total, share = 0, 0
        for index, (weight, (x, y)) in enumerate(zip(weights, where)):
            if not self.regions[material][index].any():
                continue
            color, valid = self._view(material, index)
            weight = weight * (self.sheet.sample(valid, x, y) ** 2 + 1e-4)
            total = total + self.sheet.sample(color, x, y) * weight[..., None]
            share = share + weight
        tile = total / share[..., None] * tint
        if relief:
            grid = grid + normal * self._relief(tile, rows, columns, closed, relief, density)[..., None]
        alpha = np.full((*tile.shape[:2], 1), 255.0)
        if face is not None:
            for opening in self.openings:
                front = points[..., 2] > 0
                tile[_inside_opening(points, opening, LID_LINE) & front] = LID_COLOR
                alpha[_inside_opening(points, opening) & front] = 0
        self._append(grid, np.concatenate([tile, alpha], 2), closed, flipped, name or material)

    def add_mesh(self, vertices, quads, material, name=None, bias=(1.2, 1.0, 1.0), space=None):
        """Paint any closed mesh: every face takes the drawing it faces most.

        `space` is the distance to a neighboring limb. The ink between two limbs is shared, not doubled.
        """
        vertices = np.asarray(vertices, float)
        corner = vertices[quads]
        face = np.cross(corner[:, 2] - corner[:, 0], corner[:, 3] - corner[:, 1])
        volume = np.einsum("ij,ij->", corner.mean(1) - vertices.mean(0), face)
        face = face if volume > 0 else -face
        normal = np.zeros_like(vertices)
        for k in range(4):
            np.add.at(normal, quads[:, k], face)
        normal /= np.linalg.norm(normal, axis=1, keepdims=True) + 1e-9
        ink = min(self.sheet.ink, FINE_INK * sorted(np.ptp(vertices, axis=0))[1])
        self.inks[name or material] = ink
        near = np.full(len(vertices), 99.0) if space is None else space
        painted = vertices - normal * (ink * np.clip(near / (3 * ink + 1e-9), 0.2, 1))[:, None]
        cx, cs, cb = self.centers
        seen = normal[quads].mean(1)
        facing = np.stack([seen[:, 2] * bias[0], np.abs(seen[:, 0]) * bias[1], -seen[:, 2] * bias[2]], 1)
        usable = [bool(self.regions[material][n].any()) for n in range(3)]
        if usable[1]:
            # A limb covers the side of its neighbor, so the front and back drawings do not show it.
            facing[near[quads].mean(1) < 2 * CREASE[1], ::2] -= 0.8
        view = np.argmax(np.where(usable, facing, -9), 1)
        scale, shift = self.sheet.upscale, (self.sheet.upscale - 1) / 2
        across = (vertices[:, 0] + cx, cs - vertices[:, 2], cb - vertices[:, 0], cs - vertices[:, 2])
        toward = (vertices[:, 2], np.abs(vertices[:, 0]), -vertices[:, 2], -np.abs(vertices[:, 0]))
        # The side drawing shows the outside of a limb. Its inside gets the calm colors around it.
        inward = -np.sign(vertices[:, 0].mean()) * seen[:, 0]
        if np.ptp(vertices[:, 0]) < 2 * abs(vertices[:, 0].mean()) and usable[0] and usable[2]:
            view[(view == 1) & (inward > 0)] = 3
        for index in range(4):
            chosen = quads[view == index]
            if not len(chosen):
                continue
            spot = np.stack([across[index], vertices[:, 1]], 1) * scale + shift
            left, top = (np.floor(spot.min(0)).astype(int) - 3).clip(0)
            right, bottom = np.ceil(spot.max(0)).astype(int) + 4
            if index == 3:
                tile = self._inside(material, vertices[np.unique(chosen)], (left, top, right, bottom))
            else:
                tile = self._view(material, index)[0][top:bottom, left:right]
            tile = self._crease(tile, spot - [left, top], chosen, near, toward[index])
            height, width = tile.shape[:2]
            uv = (spot - [left, top] + 0.5) / [width, height]
            used, local = np.unique(chosen, return_inverse=True)
            # Saving mirrors the axes once, which turns every face around.
            local = local.reshape(-1, 4)[:, ::-1] if volume > 0 else local.reshape(-1, 4)
            self.parts.append((painted[used], uv[used], local))
            self.tiles.append(np.clip(np.concatenate([tile, np.full((height, width, 1), 255.0)], 2), 0, 255).astype(np.uint8))
            self.names.append(name or material)

    def _inside(self, material, points, box):
        """Side tile for surfaces that face the body: front colors in front, back colors behind, no strokes."""
        left, top, right, bottom = box
        scale, shift = self.sheet.upscale, (self.sheet.upscale - 1) / 2
        rows = points[:, 1] * scale + shift - top
        columns = (self.centers[1] - points[:, 2]) * scale + shift - left
        edges = []
        for index, x in ((0, points[:, 0] + self.centers[0]), (2, self.centers[2] - points[:, 0])):
            color = self.sheet.sample(self._calm(material, index), x[None], points[None, :, 1]).reshape(-1, 3)
            weight = gaussian_filter1d(np.bincount(rows.astype(int), minlength=bottom - top).astype(float), 3 * scale) + 1e-6
            total = [np.bincount(rows.astype(int), color[:, k], bottom - top) for k in range(3)]
            edges.append(np.stack([gaussian_filter1d(t, 3 * scale) for t in total], 1) / weight[:, None])
        far, close = np.percentile(columns, 85), np.percentile(columns, 15)
        mix = np.clip((np.arange(right - left) - close) / max(far - close, 1), 0, 1)
        mix = (mix * mix * (3 - 2 * mix))[None, :, None]
        return edges[0][:, None] * (1 - mix) + edges[1][:, None] * mix

    def _calm(self, material, index):
        """The drawing without its strokes, just broad color."""
        key = (material, index, "calm")
        if key not in self._views:
            self._views[key] = _wide_blur(self._view(material, index)[0].astype(np.float32), 4.0 * self.sheet.upscale)
        return self._views[key]

    def _crease(self, tile, spot, quads, near, toward):
        """Ink the narrow gap between two limbs. Nearer surfaces cover farther ones."""
        if not self.sheet.ink or near.min() > CREASE[1]:
            return tile
        scale = self.sheet.upscale
        space = np.full(tile.shape[:2], 4.0, np.float32)
        order = np.argsort(toward[quads].mean(1))
        value = np.minimum(near[quads].mean(1), 4.0)
        for quad in order:
            cv2.fillConvexPoly(space, np.round(spot[quads[quad]]).astype(np.int32), float(value[quad]))
        dark = np.clip((CREASE[1] - cv2.GaussianBlur(space, (0, 0), 0.4 * scale)) / (CREASE[1] - CREASE[0]), 0, 1)[..., None]
        return tile * (1 - dark) + np.array(INK_COLOR, float) * dark

    def _append(self, grid, tile, closed, flipped, name):
        self.parts.append((grid, closed, flipped))
        self.tiles.append(np.clip(tile, 0, 255).astype(np.uint8))
        self.names.append(name)

    def add_eye(self, name, corners, lids, iris, radius, color, surface, ball=12.0):
        """Open the face at one eye and put a separate eyeball behind it. Call before adding the face.

        `corners` are the left and right x, `lids` the top and bottom y, `iris` its center, all relative
        to the body axis. The ball sits just behind the face grid `surface` and can be turned later.
        """
        self.openings.append((corners, lids))
        rings, around, size = 26, 48, 96
        skin = surface.reshape(-1, 3)
        away = np.hypot(skin[:, 0] - iris[0], skin[:, 1] - iris[1])
        near = skin[_inside_opening(skin, (corners, lids), 1.5) & (skin[:, 2] > 0) & (away < ball * 0.95)]
        away = np.hypot(near[:, 0] - iris[0], near[:, 1] - iris[1])
        middle = (near[:, 2] - np.sqrt(ball ** 2 - away ** 2)).min() - self.sheet.ink - 0.3
        polar, turn = np.linspace(0.001, 1.25, rings)[:, None], np.linspace(0, 2 * np.pi, around + 1)[None]
        x, y = ball * np.sin(polar) * np.cos(turn), ball * np.sin(polar) * np.sin(turn)
        grid = np.stack([iris[0] + x, iris[1] + y, middle + ball * np.cos(polar) * np.ones_like(turn)], -1)
        polar, turn = np.linspace(0.001, 1.25, size * 2)[:, None], np.linspace(0, 2 * np.pi, size * 3)[None]
        x, y = ball * np.sin(polar) * np.cos(turn) / radius, ball * np.sin(polar) * np.sin(turn) / radius
        far = np.hypot(x, y)[..., None]
        color = np.array(color, float)
        shade = np.clip(1 + 0.45 * y, 0.55, 1.35)[..., None]
        tile = np.where(far < 1, color * shade, np.array([226.0, 230.0, 233.0]) * np.clip(1.02 + 0.16 * (y + 0.2), 0.7, 1.05)[..., None])
        tile = np.where((far > 0.86) & (far < 1.08), color * 0.3, tile)
        tile = np.where(far < 0.46, [24.0, 20.0, 20.0], tile)
        tile = np.where((np.hypot(x + 0.36, y + 0.4) < 0.23)[..., None], 255.0, tile)
        self._append(grid, np.concatenate([tile, np.full((*far.shape[:2], 1), 255.0)], 2), False, True, name)

    def _relief(self, tile, rows, columns, closed, strength, density):
        gray = tile.mean(2).astype(np.float32)
        fold = cv2.GaussianBlur(gray, (0, 0), density * 1.6) - cv2.GaussianBlur(gray, (0, 0), density * 7)
        at = np.meshgrid(np.linspace(0, gray.shape[0] - 1, rows), np.linspace(0, gray.shape[1] - 1, columns), indexing="ij")
        lift = map_coordinates(np.clip(fold / 22, -0.8, 0.4) * strength, at, order=1)
        if closed:
            lift[:, 0] = lift[:, -1] = (lift[:, 0] + lift[:, -1]) / 2
        lift[[0, -1]] *= 0.3
        return lift

    def _pack(self):
        place, x, y, tallest = {}, 0, 0, 0
        for index in sorted(range(len(self.tiles)), key=lambda n: -self.tiles[n].shape[0]):
            height, width = (n + 2 * PADDING for n in self.tiles[index].shape[:2])
            if x + width > ATLAS_WIDTH:
                x, y, tallest = 0, y + tallest, 0
            place[index] = (x + PADDING, y + PADDING)
            x, tallest = x + width, max(tallest, height)
        atlas = np.zeros((y + tallest, ATLAS_WIDTH, 4), np.uint8)
        for index, (left, top) in place.items():
            tile = cv2.copyMakeBorder(self.tiles[index], *[PADDING] * 4, cv2.BORDER_REPLICATE)
            atlas[top - PADDING:top - PADDING + tile.shape[0], left - PADDING:left - PADDING + tile.shape[1]] = tile
        return atlas, place

    def save(self, folder: Path) -> tuple[Path, Path]:
        """Write mesh.obj (+Z up, -Y front) and tex.png."""
        folder.mkdir(parents=True, exist_ok=True)
        atlas, place = self._pack()
        tall, wide = atlas.shape[:2]
        points, uvs, faces, starts = [], [], [], {}
        welded = {}
        for index, part in enumerate(self.parts):
            height, width = self.tiles[index].shape[:2]
            left, top = place[index]
            if part[0].ndim == 2:  # A free mesh; its views share points so shading stays smooth.
                spots, uv, quads = part
                if self.names[index] != (self.names[index - 1] if index else None):
                    welded = {}
                    starts[len(faces)] = f"{self.names[index]}_{index}"
                number = []
                for p in spots:
                    key = tuple(np.round(p, 5))
                    if key not in welded:
                        points.append((p[0] / 100, -p[2] / 100, -p[1] / 100))
                        welded[key] = len(points)
                    number.append(welded[key])
                first_uv = len(uvs) + 1
                uvs += [((left + u * width) / wide, 1 - (top + v * height) / tall) for u, v in uv]
                faces += [[(number[k], first_uv + k) for k in quad] for quad in quads]
                continue
            grid, closed, flipped = part
            rows, columns = grid.shape[:2]
            starts[len(faces)] = f"{self.names[index]}_{index}"
            first, first_uv = len(points) + 1, len(uvs) + 1
            unique = columns - 1 if closed else columns
            points += [(p[0] / 100, -p[2] / 100, -p[1] / 100) for p in grid[:, :unique].reshape(-1, 3)]
            uvs += [((left + 0.5 + j / (columns - 1) * (width - 1)) / wide, 1 - (top + 0.5 + i / (rows - 1) * (height - 1)) / tall)
                    for i in range(rows) for j in range(columns)]

            def corner(i, j, first=first, first_uv=first_uv, unique=unique, columns=columns, closed=closed):
                return first + i * unique + (j % unique if closed else j), first_uv + i * columns + j

            for i in range(rows - 1):
                for j in range(columns - 1):
                    quad = [corner(i, j), corner(i + 1, j), corner(i + 1, j + 1), corner(i, j + 1)]
                    faces.append(quad[::-1] if flipped else quad)
            for i in (0, rows - 1) if closed else ():
                start = first - 1 + i * unique
                points.append(tuple(np.mean(points[start:start + unique], 0)))
                hub = (len(points), corner(i, 0)[1])
                for j in range(unique):
                    cap = [hub, (corner(i, j)[0], hub[1]), (corner(i, j + 1)[0], hub[1])]
                    faces.append(cap[::-1] if (i > 0) != flipped else cap)
        mesh, texture = folder / "mesh.obj", folder / "tex.png"
        lines = [f"# ink {self.sheet.ink / 100:.4f}"]  # Outline thickness for the renderer.
        lines += ["v %.5f %.5f %.5f" % p for p in points] + ["vt %.6f %.6f" % p for p in uvs]
        for number, face in enumerate(faces):
            if number in starts:
                lines.append(f"o {starts[number]}")
            lines.append("f " + " ".join(f"{a}/{b}" for a, b in face))
        inks = {name: round(self.inks.get(name, self.sheet.ink) / 100, 4) for name in set(self.names)}
        (folder / "ink.json").write_text(json.dumps(inks, indent=1) + "\n", encoding="utf-8")
        mesh.write_text("\n".join(lines) + "\n", encoding="utf-8")
        cv2.imwrite(str(texture), atlas)
        return mesh, texture
