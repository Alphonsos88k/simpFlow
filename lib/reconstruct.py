"""Image-to-3D relief reconstruction, subject isolation, and endpoint client for simpFlow.

Provides hint-validated subject isolation (OpenCV GrabCut with multi-zone
border seeding and a border-flood fallback), a pure-NumPy Felzenszwalb-Huttenlocher
Euclidean distance transform, watertight relief mesh export (OBJ + PNG + JSON
metadata) in simpFlow world coordinates (+Z up, -Y front, centered on X=0/Y=0,
grounded at Z=0), and an optional HTTP reconstruction endpoint client.
"""

from __future__ import annotations

import base64
from collections import deque
import json
import math
import mimetypes
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import numpy as np
from PIL import Image, ImageOps
import requests

try:
    import cv2 as _cv2  # type: ignore[import-not-found]
except Exception:  # A broken OpenCV wheel can fail with more than ImportError.
    _cv2 = None

_MAX_SEGMENT_DIM = 512
_BORDER_STRIP_PX = 3
_NEIGHBOR_DELTA_LIMIT = 28.0
_MIN_BG_THRESHOLD = 24.0
_MAX_BG_THRESHOLD = 68.0
_ALPHA_TRANSPARENT_CUTOFF = 240
_ALPHA_FG_CUTOFF = 128
_ALPHA_MODE_MIN_RATIO = 0.02
_MIN_FG_RATIO = 0.02
_MAX_FG_RATIO = 0.96
_MAX_HINT_POINTS = 250
_GRABCUT_ITERS = 5
_KEEP_SECONDARY_AREA_RATIO = 0.15
_BACK_RELIEF_SCALE = 0.85
_TARGET_HEIGHT = 2.85
_MAX_TEX_DIM = 1024
_HEIGHT_SMOOTH_PASSES = 2
_RELIEF_EXPONENT = 0.55
_MIN_RIM_FRACTION = 0.025


def _elliptical_center_mask(height: int, width: int) -> np.ndarray:
    """Return a centered elliptical foreground mask for degenerate inputs."""
    cy = (height - 1) * 0.5
    cx = (width - 1) * 0.5
    ry = max(height * 0.42, 1e-6)
    rx = max(width * 0.42, 1e-6)
    yy, xx = np.ogrid[:height, :width]
    return ((yy - cy) / ry) ** 2 + ((xx - cx) / rx) ** 2 <= 1.0


def _border_flood_background(rgb: np.ndarray) -> np.ndarray:
    """Find exterior background pixels connected to the image perimeter.

    Uses a 4-connected BFS gated by both distance from the median border color
    and step-to-step neighbor delta so interior highlights matching the
    background (e.g. white eyes or belly inside a dark outline) stay intact.
    """
    h, w, _ = rgb.shape
    strip = min(_BORDER_STRIP_PX, max(1, min(h, w)))

    border_mask = np.zeros((h, w), dtype=bool)
    border_mask[:strip, :] = True
    border_mask[h - strip :, :] = True
    border_mask[:, :strip] = True
    border_mask[:, w - strip :] = True

    rgb_f = rgb.astype(np.float32)
    border_pixels = rgb_f[border_mask]
    median_rgb = np.median(border_pixels, axis=0)
    border_dists = np.linalg.norm(border_pixels - median_rgb, axis=1)
    std_border = float(np.std(border_dists))
    bg_threshold = max(_MIN_BG_THRESHOLD, min(std_border * 2.2, _MAX_BG_THRESHOLD))
    bg_threshold_sq = bg_threshold * bg_threshold
    neighbor_limit_sq = _NEIGHBOR_DELTA_LIMIT * _NEIGHBOR_DELTA_LIMIT

    dist_sq_map = np.sum((rgb_f - median_rgb) ** 2, axis=2)

    # Flatten to Python lists to avoid per-pixel NumPy scalar overhead in BFS.
    total = h * w
    r_list = rgb_f[:, :, 0].ravel().tolist()
    g_list = rgb_f[:, :, 1].ravel().tolist()
    b_list = rgb_f[:, :, 2].ravel().tolist()
    dist_sq_list = dist_sq_map.ravel().tolist()
    visited = bytearray(total)
    queue: deque[int] = deque()

    def _try_seed(idx: int) -> None:
        if not visited[idx] and dist_sq_list[idx] <= bg_threshold_sq:
            visited[idx] = 1
            queue.append(idx)

    for c in range(w):
        _try_seed(c)
        _try_seed((h - 1) * w + c)
    for r in range(1, h - 1):
        _try_seed(r * w)
        _try_seed(r * w + (w - 1))

    # 4-connectivity avoids leaking diagonally across 1px dark outlines.
    while queue:
        idx = queue.popleft()
        cr = r_list[idx]
        cg = g_list[idx]
        cb = b_list[idx]
        row = idx // w
        col = idx - row * w

        if row > 0:
            nxt = idx - w
            if not visited[nxt] and dist_sq_list[nxt] <= bg_threshold_sq:
                dr = r_list[nxt] - cr
                dg = g_list[nxt] - cg
                db = b_list[nxt] - cb
                if dr * dr + dg * dg + db * db <= neighbor_limit_sq:
                    visited[nxt] = 1
                    queue.append(nxt)
        if row + 1 < h:
            nxt = idx + w
            if not visited[nxt] and dist_sq_list[nxt] <= bg_threshold_sq:
                dr = r_list[nxt] - cr
                dg = g_list[nxt] - cg
                db = b_list[nxt] - cb
                if dr * dr + dg * dg + db * db <= neighbor_limit_sq:
                    visited[nxt] = 1
                    queue.append(nxt)
        if col > 0:
            nxt = idx - 1
            if not visited[nxt] and dist_sq_list[nxt] <= bg_threshold_sq:
                dr = r_list[nxt] - cr
                dg = g_list[nxt] - cg
                db = b_list[nxt] - cb
                if dr * dr + dg * dg + db * db <= neighbor_limit_sq:
                    visited[nxt] = 1
                    queue.append(nxt)
        if col + 1 < w:
            nxt = idx + 1
            if not visited[nxt] and dist_sq_list[nxt] <= bg_threshold_sq:
                dr = r_list[nxt] - cr
                dg = g_list[nxt] - cg
                db = b_list[nxt] - cb
                if dr * dr + dg * dg + db * db <= neighbor_limit_sq:
                    visited[nxt] = 1
                    queue.append(nxt)

    return np.frombuffer(visited, dtype=np.uint8).reshape(h, w).astype(bool)


def _smooth_binary_mask(mask: np.ndarray) -> np.ndarray:
    """Apply a single 3x3 box-average smoothing pass and threshold at 0.5."""
    padded = np.pad(mask.astype(np.float32), pad_width=1, mode="edge")
    acc = (
        padded[:-2, :-2]
        + padded[:-2, 1:-1]
        + padded[:-2, 2:]
        + padded[1:-1, :-2]
        + padded[1:-1, 1:-1]
        + padded[1:-1, 2:]
        + padded[2:, :-2]
        + padded[2:, 1:-1]
        + padded[2:, 2:]
    )
    return (acc / 9.0) > 0.5


def _keep_components(mask: np.ndarray, keep_mask: np.ndarray | None = None) -> np.ndarray:
    """Keep the largest 8-connected component, `keep_mask` hits, and large interior parts.

    Retaining non-border components at least 15% of the largest area prevents
    dropping detached lower-body pieces or two-piece outfits while still pruning
    small noise and edge artifacts.
    """
    h, w = mask.shape
    total = h * w
    data = mask.ravel().tolist()
    keep_data = keep_mask.ravel().tolist() if keep_mask is not None else None
    visited = bytearray(total)
    components: list[tuple[list[int], bool, bool]] = []
    best_size = 0

    for start in range(total):
        if not data[start] or visited[start]:
            continue
        visited[start] = 1
        stack = [start]
        component: list[int] = []
        touches_keep = False
        touches_border = False
        while stack:
            idx = stack.pop()
            component.append(idx)
            if keep_data is not None and keep_data[idx]:
                touches_keep = True
            row = idx // w
            col = idx - row * w
            if row < 2 or row >= h - 2 or col < 2 or col >= w - 2:
                touches_border = True
            r_lo = max(0, row - 1)
            r_hi = min(h, row + 2)
            c_lo = max(0, col - 1)
            c_hi = min(w, col + 2)
            for nr in range(r_lo, r_hi):
                base = nr * w
                for nc in range(c_lo, c_hi):
                    nxt = base + nc
                    if data[nxt] and not visited[nxt]:
                        visited[nxt] = 1
                        stack.append(nxt)
        if len(component) > best_size:
            best_size = len(component)
        components.append((component, touches_keep, touches_border))

    out = np.zeros(total, dtype=bool)
    min_secondary = best_size * _KEEP_SECONDARY_AREA_RATIO
    for component, touches_keep, touches_border in components:
        size = len(component)
        if size == best_size or touches_keep or (not touches_border and size >= min_secondary):
            out[component] = True
    return out.reshape(h, w)


def _keep_largest_component(mask: np.ndarray) -> np.ndarray:
    """Keep only the largest 8-connected foreground component in a boolean mask."""
    return _keep_components(mask)


def _unit_float(value: Any, label: str) -> float:
    """Validate a finite non-boolean number in [0.0, 1.0] and return it as float."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number in [0, 1].")
    num = float(value)
    if not math.isfinite(num) or num < 0.0 or num > 1.0:
        raise ValueError(f"{label} must be a finite number in [0, 1].")
    return num


def validate_hints(obj: Any) -> dict[str, Any]:
    """Validate and normalize subject isolation hints.

    Accepts `None` or a dict with optional keys `box` (`[x0, y0, x1, y1]`),
    `keep` (list of `[x, y, r]`), and `drop` (list of `[x, y, r]`). All numeric
    coordinates must be finite non-boolean numbers in `[0.0, 1.0]`.
    """
    if obj is None:
        return {"box": None, "keep": [], "drop": []}
    if not isinstance(obj, dict):
        raise ValueError("Hints must be an object with box, keep, and drop.")
    extra = set(obj.keys()) - {"box", "keep", "drop"}
    if extra:
        raise ValueError(f"Unsupported hint keys: {', '.join(sorted(map(str, extra)))}.")

    raw_box = obj.get("box")
    box: list[float] | None = None
    if raw_box is not None:
        if not isinstance(raw_box, list) or len(raw_box) != 4:
            raise ValueError("box must be a list of 4 numbers [x0, y0, x1, y1].")
        box = [_unit_float(v, "box") for v in raw_box]
        if box[0] >= box[2] or box[1] >= box[3]:
            raise ValueError("box must satisfy x0 < x1 and y0 < y1.")

    points: dict[str, list[list[float]]] = {}
    for key in ("keep", "drop"):
        raw_items = obj.get(key)
        if raw_items is None:
            points[key] = []
            continue
        if not isinstance(raw_items, list):
            raise ValueError(f"{key} must be a list of [x, y, r] entries.")
        if len(raw_items) > _MAX_HINT_POINTS:
            raise ValueError(f"{key} may contain at most {_MAX_HINT_POINTS} entries.")
        parsed: list[list[float]] = []
        for entry in raw_items:
            if not isinstance(entry, list) or len(entry) != 3:
                raise ValueError(f"Each {key} entry must be [x, y, r].")
            parsed.append([_unit_float(v, key) for v in entry])
        points[key] = parsed

    return {"box": box, "keep": points["keep"], "drop": points["drop"]}


def _hints_are_empty(hints: dict[str, Any]) -> bool:
    """Return True when normalized hints specify no box, keep, or drop marks."""
    return hints["box"] is None and not hints["keep"] and not hints["drop"]


# Hint coordinates use the client's edge convention: 0.0 is the left/top edge of the
# first pixel and 1.0 the right/bottom edge of the last, so pixel i spans [i, i + 1) and
# its centre sits at i + 0.5. Every mapping below (any resolution: work, source, crop,
# grid) goes through these helpers so marks land on the same pixels at every scale.
_PX_EPS = 1e-6  # absorbs float noise such as 0.7 * 10 == 7.000000000000001


def _norm_to_px(value: float, size: int) -> float:
    """Map a normalized edge coordinate to continuous pixel-index space (centre of pixel i is i)."""
    return min(1.0, max(0.0, value)) * size - 0.5


def _edge_floor(value: float, size: int) -> int:
    """Pixel index of the first pixel touched by a normalized leading edge, clamped to [0, size]."""
    return max(0, min(size, int(math.floor(value * size + _PX_EPS))))


def _edge_ceil(value: float, size: int) -> int:
    """Exclusive pixel index past a normalized trailing edge, clamped to [0, size]."""
    return max(0, min(size, int(math.ceil(value * size - _PX_EPS))))


def _paint_circles_mask(height: int, width: int, points: list[list[float]]) -> np.ndarray:
    """Rasterize normalized `[x, y, r]` brush circles into a boolean mask.

    Pixels are included when their centre lies within the circle. Radii are in
    image-width units (as drawn by the client) with a 2 px floor so tiny dabs still hit.
    """
    mask = np.zeros((height, width), dtype=bool)
    if not points:
        return mask
    yy, xx = np.ogrid[:height, :width]
    for cx_n, cy_n, r_n in points:
        cx = _norm_to_px(cx_n, width)
        cy = _norm_to_px(cy_n, height)
        rad = max(2.0, r_n * width)
        mask |= (yy - cy) ** 2 + (xx - cx) ** 2 <= rad * rad + _PX_EPS
    return mask


def _box_to_rect(box: list[float], height: int, width: int) -> tuple[int, int, int, int]:
    """Convert normalized `[x0, y0, x1, y1]` to a clamped `(x, y, w, h)` GrabCut rect.

    The rect covers every pixel the box touches (outward rounding, float noise ignored)
    and is at least 2 px each way, as GrabCut requires.
    """
    x0 = min(max(0, width - 2), _edge_floor(box[0], width))
    y0 = min(max(0, height - 2), _edge_floor(box[1], height))
    x1 = min(width, max(x0 + 2, _edge_ceil(box[2], width)))
    y1 = min(height, max(y0 + 2, _edge_ceil(box[3], height)))
    return x0, y0, x1 - x0, y1 - y0


def _fill_interior_holes(mask: np.ndarray, drop_mask: np.ndarray | None = None) -> np.ndarray:
    """Fill enclosed background holes unless an explicit drop mark touches that hole."""
    h, w = mask.shape
    inv = (~mask).astype(np.uint8)
    # 1px background border guarantees all exterior background connects to (0, 0).
    padded = np.pad(inv, pad_width=1, mode="constant", constant_values=1)

    if _cv2 is not None:
        ff_mask = np.zeros((padded.shape[0] + 2, padded.shape[1] + 2), dtype=np.uint8)
        _cv2.floodFill(padded, ff_mask, (0, 0), 2)
        holes = padded[1:-1, 1:-1] == 1
    else:
        ph, pw = padded.shape
        ext_vals = padded.ravel().tolist()
        visited = bytearray(ph * pw)
        queue: deque[int] = deque([0])
        visited[0] = 1
        while queue:
            idx = queue.popleft()
            row = idx // pw
            col = idx - row * pw
            if row > 0:
                nxt = idx - pw
                if ext_vals[nxt] and not visited[nxt]:
                    visited[nxt] = 1
                    queue.append(nxt)
            if row + 1 < ph:
                nxt = idx + pw
                if ext_vals[nxt] and not visited[nxt]:
                    visited[nxt] = 1
                    queue.append(nxt)
            if col > 0:
                nxt = idx - 1
                if ext_vals[nxt] and not visited[nxt]:
                    visited[nxt] = 1
                    queue.append(nxt)
            if col + 1 < pw:
                nxt = idx + 1
                if ext_vals[nxt] and not visited[nxt]:
                    visited[nxt] = 1
                    queue.append(nxt)
        ext = np.frombuffer(visited, dtype=np.uint8).reshape(ph, pw)[1:-1, 1:-1].astype(bool)
        holes = (~mask) & (~ext)

    if not np.any(holes):
        return mask

    if drop_mask is not None and np.any(drop_mask & holes):
        if _cv2 is not None:
            num_labels, labels = _cv2.connectedComponents(holes.astype(np.uint8), connectivity=4)
            drop_labels = set(np.unique(labels[drop_mask & holes]).tolist())
            drop_labels.discard(0)
            if drop_labels and num_labels > 1:
                holes = holes & (~np.isin(labels, list(drop_labels)))
        else:
            # Leave any hole region touched by an explicit drop circle unfilled.
            holes = np.zeros_like(holes)
    return mask | holes


def _postprocess_mask(
    raw_mask: np.ndarray,
    keep_mask: np.ndarray,
    drop_mask: np.ndarray,
    use_morph: bool,
) -> np.ndarray:
    """Clean fringe noise, close interior holes, enforce hints, and keep main components."""
    mask = raw_mask.astype(bool)
    if use_morph and _cv2 is not None:
        kernel = _cv2.getStructuringElement(_cv2.MORPH_ELLIPSE, (3, 3))
        u8 = mask.astype(np.uint8) * 255
        u8 = _cv2.morphologyEx(u8, _cv2.MORPH_CLOSE, kernel)
        u8 = _cv2.morphologyEx(u8, _cv2.MORPH_OPEN, kernel)
        mask = u8 >= 128
    else:
        mask = _smooth_binary_mask(mask)

    # Fill enclosed holes before enforcing explicit marks so thin keep strokes survive
    # and user-dropped gaps between limbs stay open.
    mask = _fill_interior_holes(mask, drop_mask=drop_mask)
    if np.any(keep_mask):
        mask = mask | keep_mask
    if np.any(drop_mask):
        mask = mask & (~drop_mask)
    return _keep_components(mask, keep_mask=keep_mask if np.any(keep_mask) else None)


def _auto_grabcut_seed(bgr: np.ndarray) -> tuple[np.ndarray, float]:
    """Build multi-zone border-aware GrabCut seed mask from Lab color contrast.

    Sampling top, bottom, left, and right strips separately (plus horizontal
    edge bands) keeps multi-tone scenes such as sky + ground from bleeding into
    the foreground silhouette.
    """
    h, w, _ = bgr.shape
    lab = _cv2.cvtColor(bgr, _cv2.COLOR_BGR2LAB).astype(np.float32)
    lab_std = float(np.std(lab))

    strip = max(3, min(14, int(min(h, w) * 0.04)))
    border_mask = np.zeros((h, w), dtype=bool)
    border_mask[:strip, :] = True
    border_mask[h - strip :, :] = True
    border_mask[:, :strip] = True
    border_mask[:, w - strip :] = True

    prototypes: list[np.ndarray] = []
    for edge in (lab[:strip, :], lab[h - strip :, :]):
        thirds = np.array_split(edge.reshape(-1, 3), 3, axis=0)
        for seg in thirds:
            if seg.size:
                prototypes.append(np.median(seg, axis=0))

    min_dist = np.full((h, w), np.inf, dtype=np.float32)
    for proto in prototypes:
        d = np.linalg.norm(lab - proto, axis=2)
        np.minimum(min_dist, d, out=min_dist)

    # Compare each horizontal band against its own left+right edge pixels so
    # vertical backdrops (sky above ground/floor) match locally.
    bands = min(6, max(2, h // 24))
    band_edges = np.linspace(0, h, bands + 1, dtype=int)
    for idx in range(bands):
        y0, y1 = int(band_edges[idx]), int(band_edges[idx + 1])
        if y1 <= y0:
            continue
        side_pixels = np.concatenate(
            [lab[y0:y1, :strip, :].reshape(-1, 3), lab[y0:y1, w - strip :, :].reshape(-1, 3)],
            axis=0,
        )
        if side_pixels.size == 0:
            continue
        band_proto = np.median(side_pixels, axis=0)
        band_d = np.linalg.norm(lab[y0:y1, :, :] - band_proto, axis=2)
        np.minimum(min_dist[y0:y1, :], band_d, out=min_dist[y0:y1, :])

    border_vals = min_dist[border_mask]
    border_q75 = float(np.percentile(border_vals, 75)) if border_vals.size else 8.0
    low_thr = max(10.0, min(border_q75 * 1.4 + 4.0, 26.0))
    mid_thr = max(18.0, min(low_thr * 1.65, 42.0))

    # Exterior background: low-distance pixels 4-connected to the 1px outer border.
    low_mask = (min_dist <= low_thr).astype(np.uint8)
    num_labels, labels = _cv2.connectedComponents(low_mask, connectivity=4)
    if num_labels > 1:
        border_labels = set(
            np.unique(
                np.concatenate([labels[0, :], labels[-1, :], labels[:, 0], labels[:, -1]])
            ).tolist()
        )
        border_labels.discard(0)
        ext_bg = np.isin(labels, list(border_labels)) if border_labels else np.zeros((h, w), dtype=bool)
    else:
        ext_bg = np.zeros((h, w), dtype=bool)

    gc_mask = np.full((h, w), _cv2.GC_PR_BGD, dtype=np.uint8)

    y_lo, y_hi = int(h * 0.04), max(int(h * 0.04) + 1, int(h * 0.96))
    x_lo, x_hi = int(w * 0.04), max(int(w * 0.04) + 1, int(w * 0.96))
    central_frame = np.zeros((h, w), dtype=bool)
    central_frame[y_lo:y_hi, x_lo:x_hi] = True

    cy_lo, cy_hi = int(h * 0.12), max(int(h * 0.12) + 1, int(h * 0.88))
    cx_lo, cx_hi = int(w * 0.14), max(int(w * 0.14) + 1, int(w * 0.86))
    core_frame = np.zeros((h, w), dtype=bool)
    core_frame[cy_lo:cy_hi, cx_lo:cx_hi] = True

    salient = (min_dist > mid_thr) & central_frame
    if int(np.count_nonzero(salient)) < 16:
        salient = (min_dist > low_thr * 1.25) & central_frame

    # Bridge mid-tone interior regions (e.g. a shirt close to sky color) inside
    # the padded salient bounding box unless they connect directly to border background.
    if np.any(salient):
        s_ys, s_xs = np.nonzero(salient)
        pad_y = max(1, int(round(h * 0.03)))
        pad_x = max(1, int(round(w * 0.03)))
        by0 = max(y_lo, int(s_ys.min()) - pad_y)
        by1 = min(y_hi, int(s_ys.max()) + 1 + pad_y)
        bx0 = max(x_lo, int(s_xs.min()) - pad_x)
        bx1 = min(x_hi, int(s_xs.max()) + 1 + pad_x)
        gc_mask[by0:by1, bx0:bx1] = np.where(
            ext_bg[by0:by1, bx0:bx1], _cv2.GC_PR_BGD, _cv2.GC_PR_FGD
        )
    gc_mask[salient] = _cv2.GC_PR_FGD

    # Hard foreground core restricted to the strongest quartile so GrabCut isn't
    # over-biased toward a single bright/high-contrast patch.
    core_salient_vals = min_dist[salient & core_frame]
    if core_salient_vals.size >= 16:
        high_thr = max(mid_thr + 10.0, float(np.percentile(core_salient_vals, 75)))
        gc_mask[(min_dist >= high_thr) & core_frame] = _cv2.GC_FGD

    # Hard background restricted to exterior-connected border pixels (plus outer
    # rim matching mid_thr) so bottom-edge subjects and matching interiors survive.
    outer_rim = np.zeros((h, w), dtype=bool)
    rim = min(2, strip)
    outer_rim[:rim, :] = True
    outer_rim[h - rim :, :] = True
    outer_rim[:, :rim] = True
    outer_rim[:, w - rim :] = True
    gc_mask[(ext_bg & border_mask) | (outer_rim & (min_dist <= mid_thr))] = _cv2.GC_BGD

    return gc_mask, lab_std


def _run_grabcut(
    rgb: np.ndarray,
    hints: dict[str, Any],
    keep_mask: np.ndarray,
    drop_mask: np.ndarray,
) -> np.ndarray | None:
    """Run OpenCV GrabCut using user hints or automatic multi-zone border seeds."""
    h, w, _ = rgb.shape
    if h < 4 or w < 4:
        return None
    bgr = _cv2.cvtColor(rgb, _cv2.COLOR_RGB2BGR)
    bgd_model = np.zeros((1, 65), dtype=np.float64)
    fgd_model = np.zeros((1, 65), dtype=np.float64)
    gc_mask = np.full((h, w), _cv2.GC_PR_BGD, dtype=np.uint8)

    box = hints["box"]
    has_strokes = bool(hints["keep"] or hints["drop"])

    try:
        if box is not None and not has_strokes:
            rect = _box_to_rect(box, h, w)
            # GC_INIT_WITH_RECT needs exterior background pixels to learn the bg model.
            if rect[0] == 0 and rect[1] == 0 and rect[2] == w and rect[3] == h:
                gc_mask[:, :] = _cv2.GC_PR_FGD
                gc_mask[0, :] = _cv2.GC_BGD
                gc_mask[-1, :] = _cv2.GC_BGD
                gc_mask[:, 0] = _cv2.GC_BGD
                gc_mask[:, -1] = _cv2.GC_BGD
                _cv2.grabCut(bgr, gc_mask, None, bgd_model, fgd_model, _GRABCUT_ITERS, _cv2.GC_INIT_WITH_MASK)
            else:
                _cv2.grabCut(bgr, gc_mask, rect, bgd_model, fgd_model, _GRABCUT_ITERS, _cv2.GC_INIT_WITH_RECT)
        elif has_strokes:
            if box is not None:
                rx, ry, rw, rh = _box_to_rect(box, h, w)
                gc_mask[:, :] = _cv2.GC_BGD
                gc_mask[ry : ry + rh, rx : rx + rw] = _cv2.GC_PR_FGD
            else:
                gc_mask, _ = _auto_grabcut_seed(bgr)
            if np.any(keep_mask):
                gc_mask[keep_mask] = _cv2.GC_FGD
            if np.any(drop_mask):
                gc_mask[drop_mask] = _cv2.GC_BGD
            has_fg = bool(np.any((gc_mask == _cv2.GC_FGD) | (gc_mask == _cv2.GC_PR_FGD)))
            has_bg = bool(np.any((gc_mask == _cv2.GC_BGD) | (gc_mask == _cv2.GC_PR_BGD)))
            if not (has_fg and has_bg):
                return None
            _cv2.grabCut(bgr, gc_mask, None, bgd_model, fgd_model, _GRABCUT_ITERS, _cv2.GC_INIT_WITH_MASK)
        else:
            gc_mask, lab_std = _auto_grabcut_seed(bgr)
            if lab_std < 1.5:
                return None
            fg_count = int(np.count_nonzero((gc_mask == _cv2.GC_FGD) | (gc_mask == _cv2.GC_PR_FGD)))
            bg_count = int(np.count_nonzero((gc_mask == _cv2.GC_BGD) | (gc_mask == _cv2.GC_PR_BGD)))
            if fg_count >= 16 and bg_count >= 16:
                _cv2.grabCut(bgr, gc_mask, None, bgd_model, fgd_model, _GRABCUT_ITERS, _cv2.GC_INIT_WITH_MASK)
            else:
                inset_x = max(1, int(round(w * 0.05)))
                inset_y = max(1, int(round(h * 0.05)))
                rect = (inset_x, inset_y, max(2, w - 2 * inset_x), max(2, h - 2 * inset_y))
                _cv2.grabCut(bgr, gc_mask, rect, bgd_model, fgd_model, _GRABCUT_ITERS, _cv2.GC_INIT_WITH_RECT)
    except _cv2.error:
        if box is None and not has_strokes:
            try:
                bgd_model.fill(0.0)
                fgd_model.fill(0.0)
                gc_mask.fill(_cv2.GC_PR_BGD)
                inset_x = max(1, int(round(w * 0.05)))
                inset_y = max(1, int(round(h * 0.05)))
                rect = (inset_x, inset_y, max(2, w - 2 * inset_x), max(2, h - 2 * inset_y))
                _cv2.grabCut(bgr, gc_mask, rect, bgd_model, fgd_model, _GRABCUT_ITERS, _cv2.GC_INIT_WITH_RECT)
            except _cv2.error:
                return None
        else:
            return None

    return (gc_mask == _cv2.GC_FGD) | (gc_mask == _cv2.GC_PR_FGD)


def isolate_subject(
    image_or_path: str | Path | Image.Image,
    hints: dict[str, Any] | None = None,
) -> tuple[Image.Image, dict[str, Any]]:
    """Isolate the foreground subject of an image using alpha, GrabCut, flood-fill, or ellipse.

    Returns `(mask_img, {"method": "alpha" | "grabcut" | "flood" | "ellipse", "coverage": float})`
    where `mask_img` is an `"L"` mode image at the exact input size (`0` background,
    `255` foreground).
    """
    if isinstance(image_or_path, Image.Image):
        src_rgba = image_or_path.convert("RGBA")
    else:
        src_path = Path(image_or_path)
        with Image.open(src_path) as opened:
            src_rgba = ImageOps.exif_transpose(opened).convert("RGBA")

    orig_w, orig_h = src_rgba.size
    if orig_w <= 0 or orig_h <= 0:
        raise ValueError("Input image must have positive width and height.")

    norm_hints = validate_hints(hints)
    has_hints = not _hints_are_empty(norm_hints)

    if max(orig_w, orig_h) > _MAX_SEGMENT_DIM:
        scale = _MAX_SEGMENT_DIM / float(max(orig_w, orig_h))
        work_w = max(1, int(round(orig_w * scale)))
        work_h = max(1, int(round(orig_h * scale)))
        work_rgba = src_rgba.resize((work_w, work_h), Image.Resampling.BILINEAR)
    else:
        work_w, work_h = orig_w, orig_h
        work_rgba = src_rgba

    # Inspect alpha on the downscaled working image to avoid full-res array copies.
    work_arr = np.asarray(work_rgba, dtype=np.uint8)
    work_rgb = work_arr[:, :, :3]
    transparent_ratio = float(np.mean(work_arr[:, :, 3] < _ALPHA_TRANSPARENT_CUTOFF))

    keep_mask = _paint_circles_mask(work_h, work_w, norm_hints["keep"])
    drop_mask = _paint_circles_mask(work_h, work_w, norm_hints["drop"])

    raw_mask: np.ndarray | None = None
    method = "flood"
    if not has_hints and transparent_ratio >= _ALPHA_MODE_MIN_RATIO:
        raw_mask = work_arr[:, :, 3] >= _ALPHA_FG_CUTOFF
        method = "alpha"
    elif _cv2 is not None:
        raw_mask = _run_grabcut(work_rgb, norm_hints, keep_mask, drop_mask)
        if raw_mask is not None:
            method = "grabcut"

    if raw_mask is None:
        method = "flood"
        raw_mask = ~_border_flood_background(work_rgb)
        if norm_hints["box"] is not None:
            rx, ry, rw, rh = _box_to_rect(norm_hints["box"], work_h, work_w)
            box_mask = np.zeros((work_h, work_w), dtype=bool)
            box_mask[ry : ry + rh, rx : rx + rw] = True
            raw_mask = raw_mask & box_mask
        fg_mask = _postprocess_mask(raw_mask, keep_mask, drop_mask, use_morph=False)
    else:
        fg_mask = _postprocess_mask(raw_mask, keep_mask, drop_mask, use_morph=(method == "grabcut"))

    fg_ratio = float(np.mean(fg_mask))
    if not has_hints and (fg_ratio < _MIN_FG_RATIO or fg_ratio > _MAX_FG_RATIO):
        if method == "grabcut":
            flood_raw = ~_border_flood_background(work_rgb)
            flood_mask = _postprocess_mask(flood_raw, keep_mask, drop_mask, use_morph=False)
            flood_ratio = float(np.mean(flood_mask))
            if _MIN_FG_RATIO <= flood_ratio <= _MAX_FG_RATIO:
                fg_mask = flood_mask
                fg_ratio = flood_ratio
                method = "flood"
        if fg_ratio < _MIN_FG_RATIO or fg_ratio > _MAX_FG_RATIO:
            fg_mask = _elliptical_center_mask(work_h, work_w)
            method = "ellipse"

    mask_u8 = fg_mask.astype(np.uint8) * 255
    mask_img = Image.fromarray(mask_u8, mode="L")
    if mask_img.size != (orig_w, orig_h):
        resized = mask_img.resize((orig_w, orig_h), Image.Resampling.BILINEAR)
        final_u8 = np.where(np.asarray(resized, dtype=np.uint8) >= 128, 255, 0).astype(np.uint8)
        mask_img = Image.fromarray(final_u8, mode="L")
    else:
        final_u8 = mask_u8

    coverage = float(np.mean(final_u8 >= 128))
    return mask_img, {"method": method, "coverage": coverage}


def cutout_preview(
    image: Image.Image,
    mask: Image.Image,
    max_side: int = 512,
) -> Image.Image:
    """Apply an `"L"` mask as alpha onto `image` and thumbnail to `max_side`."""
    preview = image.convert("RGBA").copy()
    alpha = mask.convert("L")
    if alpha.size != preview.size:
        alpha = alpha.resize(preview.size, Image.Resampling.NEAREST)
    preview.putalpha(alpha)
    if max_side > 0 and max(preview.size) > max_side:
        preview.thumbnail((int(max_side), int(max_side)), Image.Resampling.LANCZOS)
    return preview


def segment_foreground(image: Image.Image, hints: dict[str, Any] | None = None) -> np.ndarray:
    """Segment an image into a 2D boolean foreground mask via `isolate_subject`."""
    mask_img, _info = isolate_subject(image, hints=hints)
    return np.asarray(mask_img, dtype=np.uint8) >= 128


def _edt_1d_squared(f: np.ndarray) -> np.ndarray:
    """Compute exact 1D squared Euclidean distance transform (Felzenszwalb-Huttenlocher)."""
    n = f.shape[0]
    f_vals = f.tolist()
    v = [0] * n
    z = [0.0] * (n + 1)
    k = -1
    inf = float("inf")

    for q in range(n):
        fq = f_vals[q]
        if fq == inf:
            continue
        if k == -1:
            k = 0
            v[0] = q
            z[0] = -inf
            z[1] = inf
            continue
        q_sq = q * q
        while True:
            r = v[k]
            s = ((fq + q_sq) - (f_vals[r] + r * r)) / (2.0 * (q - r))
            if s <= z[k]:
                k -= 1
                if k < 0:
                    break
            else:
                break
        k += 1
        v[k] = q
        z[k] = -inf if k == 0 else s
        z[k + 1] = inf

    out = np.full(n, np.inf, dtype=np.float64)
    if k == -1:
        return out

    idx = 0
    out_vals = [0.0] * n
    for q in range(n):
        while z[idx + 1] < q:
            idx += 1
        r = v[idx]
        diff = q - r
        out_vals[q] = diff * diff + f_vals[r]
    out[:] = out_vals
    return out


def _distance_transform_2d(mask: np.ndarray) -> np.ndarray:
    """Compute exact 2D squared Euclidean distance transform in pure NumPy.

    For each foreground pixel (`True`), returns the squared Euclidean distance
    to the nearest background pixel (`False`). Background pixels evaluate to 0.0.
    If the mask contains no background pixels, returns zeros to keep results finite.
    """
    fg = np.asarray(mask, dtype=bool)
    if fg.ndim != 2:
        raise ValueError("Distance transform expects a 2D boolean mask.")
    if fg.size == 0 or not np.any(~fg):
        return np.zeros(fg.shape, dtype=np.float64)

    rows, cols = fg.shape
    grid = np.where(fg, np.inf, 0.0).astype(np.float64)

    # Pass 1: exact 1D squared EDT along each column.
    col_dt = np.empty_like(grid)
    for c in range(cols):
        col_dt[:, c] = _edt_1d_squared(grid[:, c])

    # Pass 2: exact 1D squared EDT along each row of intermediate values.
    dist_sq = np.empty_like(col_dt)
    for r in range(rows):
        dist_sq[r, :] = _edt_1d_squared(col_dt[r, :])
    return dist_sq


def _masked_box_blur(height: np.ndarray, mask: np.ndarray, passes: int) -> np.ndarray:
    """Smooth a height field over foreground cells using 3x3 masked box blur passes."""
    current = np.where(mask, height, 0.0).astype(np.float64)
    weight = mask.astype(np.float64)
    for _ in range(passes):
        p_val = np.pad(current, pad_width=1, mode="constant", constant_values=0.0)
        p_wt = np.pad(weight, pad_width=1, mode="constant", constant_values=0.0)
        val_sum = (
            p_val[:-2, :-2]
            + p_val[:-2, 1:-1]
            + p_val[:-2, 2:]
            + p_val[1:-1, :-2]
            + p_val[1:-1, 1:-1]
            + p_val[1:-1, 2:]
            + p_val[2:, :-2]
            + p_val[2:, 1:-1]
            + p_val[2:, 2:]
        )
        wt_sum = (
            p_wt[:-2, :-2]
            + p_wt[:-2, 1:-1]
            + p_wt[:-2, 2:]
            + p_wt[1:-1, :-2]
            + p_wt[1:-1, 1:-1]
            + p_wt[1:-1, 2:]
            + p_wt[2:, :-2]
            + p_wt[2:, 1:-1]
            + p_wt[2:, 2:]
        )
        current = np.where(mask & (wt_sum > 0.0), val_sum / np.maximum(wt_sum, 1e-12), 0.0)
    return current


def _resolve_diagonal_pinches(mask: np.ndarray) -> np.ndarray:
    """Fill 2x2 diagonal checkerboard corners so all mesh vertices remain manifold."""
    fixed = mask.copy()
    h, w = fixed.shape
    if h < 2 or w < 2:
        return fixed
    for _ in range(3):
        a = fixed[:-1, :-1]
        b = fixed[:-1, 1:]
        c = fixed[1:, :-1]
        d = fixed[1:, 1:]
        diag1 = a & d & ~b & ~c
        diag2 = b & c & ~a & ~d
        if not (np.any(diag1) or np.any(diag2)):
            break
        rs, cs = np.nonzero(diag1)
        fixed[rs, cs + 1] = True
        rs, cs = np.nonzero(diag2)
        fixed[rs, cs] = True
    return fixed


def _build_relief_mesh(
    mask: np.ndarray,
    thickness: float,
) -> tuple[list[tuple[float, float, float]], list[tuple[float, float]], list[tuple[tuple[int, int], ...]]]:
    """Build a watertight front/back/rim quad mesh in simpFlow world coordinates.

    Coordinates follow +Z up, -Y front, centered on X=0 and Y=0, bottom at Z=0.0,
    with normalized height ~2.85 units.
    """
    gh, gw = mask.shape
    # Pad by 1px background so foreground cells touching the crop border still round down cleanly.
    padded_mask = np.pad(mask, pad_width=1, mode="constant", constant_values=False)
    dist_sq = _distance_transform_2d(padded_mask)[1:-1, 1:-1]
    dist = np.sqrt(np.maximum(dist_sq, 0.0))
    smoothed = _masked_box_blur(dist, mask, passes=_HEIGHT_SMOOTH_PASSES)

    # Accumulate adjacent foreground cell heights at shared (gh + 1) x (gw + 1) grid corners.
    corner_sum = np.zeros((gh + 1, gw + 1), dtype=np.float64)
    corner_cnt = np.zeros((gh + 1, gw + 1), dtype=np.int32)
    mask_f = mask.astype(np.int32)
    cell_h = np.where(mask, smoothed, 0.0)
    for dr in (0, 1):
        for dc in (0, 1):
            corner_sum[dr : dr + gh, dc : dc + gw] += cell_h
            corner_cnt[dr : dr + gh, dc : dc + gw] += mask_f

    used_corners = corner_cnt > 0
    corner_avg = np.zeros_like(corner_sum)
    corner_avg[used_corners] = corner_sum[used_corners] / corner_cnt[used_corners]

    max_h = float(np.max(corner_avg))
    if max_h <= 1e-12:
        d_norm = np.where(used_corners, 1.0, 0.0)
    else:
        d_norm = np.clip(corner_avg / max_h, 0.0, 1.0)

    min_relief = max(thickness * _MIN_RIM_FRACTION, 1e-4)
    front_relief = np.maximum(thickness * np.power(d_norm, _RELIEF_EXPONENT), min_relief)
    back_relief = front_relief * _BACK_RELIEF_SCALE

    cell_size = _TARGET_HEIGHT / float(max(gh, 1))
    vertices: list[tuple[float, float, float]] = []
    uvs: list[tuple[float, float]] = []
    front_idx = np.full((gh + 1, gw + 1), -1, dtype=np.int32)
    back_idx = np.full((gh + 1, gw + 1), -1, dtype=np.int32)
    uv_idx = np.full((gh + 1, gw + 1), -1, dtype=np.int32)

    urs, ucs = np.nonzero(used_corners)
    for vr_np, vc_np in zip(urs, ucs):
        vr = int(vr_np)
        vc = int(vc_np)
        x = vc * cell_size
        z = (gh - vr) * cell_size
        yf = -float(front_relief[vr, vc])
        yb = float(back_relief[vr, vc])
        # OBJ UV origin is bottom-left while image rows run top-to-bottom.
        u = vc / float(gw)
        v = 1.0 - (vr / float(gh))

        uv_idx[vr, vc] = len(uvs) + 1
        uvs.append((u, v))
        front_idx[vr, vc] = len(vertices) + 1
        vertices.append((x, yf, z))
        back_idx[vr, vc] = len(vertices) + 1
        vertices.append((x, yb, z))

    faces: list[tuple[tuple[int, int], ...]] = []
    frs, fcs = np.nonzero(mask)
    for r_np, c_np in zip(frs, fcs):
        r = int(r_np)
        c = int(c_np)

        tl_f, tr_f = int(front_idx[r, c]), int(front_idx[r, c + 1])
        bl_f, br_f = int(front_idx[r + 1, c]), int(front_idx[r + 1, c + 1])
        tl_b, tr_b = int(back_idx[r, c]), int(back_idx[r, c + 1])
        bl_b, br_b = int(back_idx[r + 1, c]), int(back_idx[r + 1, c + 1])
        tl_t, tr_t = int(uv_idx[r, c]), int(uv_idx[r, c + 1])
        bl_t, br_t = int(uv_idx[r + 1, c]), int(uv_idx[r + 1, c + 1])

        # Front quad oriented outward toward -Y; back quad reversed toward +Y.
        faces.append(((tl_f, tl_t), (bl_f, bl_t), (br_f, br_t), (tr_f, tr_t)))
        faces.append(((tl_b, tl_t), (tr_b, tr_t), (br_b, br_t), (bl_b, bl_t)))

        # Rim quads emit opposite half-edges to both front and back faces for watertight closure.
        if c == 0 or not mask[r, c - 1]:
            faces.append(((bl_f, bl_t), (tl_f, tl_t), (tl_b, tl_t), (bl_b, bl_t)))
        if r == gh - 1 or not mask[r + 1, c]:
            faces.append(((br_f, br_t), (bl_f, bl_t), (bl_b, bl_t), (br_b, br_t)))
        if c == gw - 1 or not mask[r, c + 1]:
            faces.append(((tr_f, tr_t), (br_f, br_t), (br_b, br_t), (tr_b, tr_t)))
        if r == 0 or not mask[r - 1, c]:
            faces.append(((tl_f, tl_t), (tr_f, tr_t), (tr_b, tr_t), (tl_b, tl_t)))

    xs = [pt[0] for pt in vertices]
    ys = [pt[1] for pt in vertices]
    zs = [pt[2] for pt in vertices]
    x_shift = 0.5 * (min(xs) + max(xs))
    y_shift = 0.5 * (min(ys) + max(ys))
    z_shift = min(zs)
    vertices = [(x - x_shift, y - y_shift, z - z_shift) for (x, y, z) in vertices]
    return vertices, uvs, faces


def image_to_3d_obj(
    image_path: str | Path,
    output_dir: str | Path,
    thickness: float = 0.44,
    grid_res: int = 112,
    hints: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Reconstruct a watertight 3D relief OBJ mesh and texture from a 2D image.

    Runs `isolate_subject` at working resolution (up to 512px) before cropping,
    applies the isolated mask to `source_tex.png` alpha to avoid edge bleed,
    and writes `source_mesh.obj` and `meta.json` inside `output_dir`.
    Returns `{"mesh": str, "texture": str, "meta": dict}`.
    """
    src_path = Path(image_path)
    out_dir = Path(output_dir)
    if not src_path.is_file():
        raise FileNotFoundError(f"Input image not found: {src_path}")
    if thickness <= 0.0:
        raise ValueError("thickness must be positive.")

    grid_cap = max(8, int(grid_res))
    out_dir.mkdir(parents=True, exist_ok=True)

    with Image.open(src_path) as opened:
        src_rgba = ImageOps.exif_transpose(opened).convert("RGBA")

    src_w, src_h = src_rgba.size
    mask_img, iso_info = isolate_subject(src_rgba, hints=hints)
    full_mask = np.asarray(mask_img, dtype=np.uint8) >= 128
    if not np.any(full_mask):
        full_mask = _elliptical_center_mask(src_h, src_w)

    ys, xs = np.nonzero(full_mask)
    r0, r1 = int(ys.min()), int(ys.max())
    c0, c1 = int(xs.min()), int(xs.max())

    crop_mask = full_mask[r0 : r1 + 1, c0 : c1 + 1]
    crop_alpha = Image.fromarray(crop_mask.astype(np.uint8) * 255, mode="L")
    cropped_tex = src_rgba.crop((c0, r0, c1 + 1, r1 + 1))
    cropped_tex.putalpha(crop_alpha)

    if max(cropped_tex.size) > _MAX_TEX_DIM:
        tex_scale = _MAX_TEX_DIM / float(max(cropped_tex.size))
        tex_w = max(1, int(round(cropped_tex.width * tex_scale)))
        tex_h = max(1, int(round(cropped_tex.height * tex_scale)))
        cropped_tex = cropped_tex.resize((tex_w, tex_h), Image.Resampling.LANCZOS)

    crop_scale = min(grid_cap / float(cropped_tex.width), grid_cap / float(cropped_tex.height))
    grid_w = max(2, min(grid_cap, int(round(cropped_tex.width * crop_scale))))
    grid_h = max(2, min(grid_cap, int(round(cropped_tex.height * crop_scale))))

    grid_mask = (
        np.asarray(crop_alpha.resize((grid_w, grid_h), Image.Resampling.BILINEAR), dtype=np.uint8)
        >= 128
    )
    if not np.any(grid_mask):
        grid_mask = (
            np.asarray(crop_alpha.resize((grid_w, grid_h), Image.Resampling.NEAREST), dtype=np.uint8)
            >= 128
        )

    norm_hints = validate_hints(hints)
    if norm_hints["keep"]:
        crop_w_px = max(1, c1 - c0 + 1)
        crop_h_px = max(1, r1 - r0 + 1)
        remapped_keep: list[list[float]] = []
        for kx, ky, kr in norm_hints["keep"]:
            px = kx * src_w
            py = ky * src_h
            if c0 <= px <= c1 + 1 and r0 <= py <= r1 + 1:
                remapped_keep.append([
                    min(1.0, max(0.0, (px - c0) / float(crop_w_px))),
                    min(1.0, max(0.0, (py - r0) / float(crop_h_px))),
                    min(1.0, max(0.0, kr * src_w / float(crop_w_px))),
                ])
        grid_keep = _paint_circles_mask(grid_h, grid_w, remapped_keep) if remapped_keep else None
        grid_mask = _keep_components(grid_mask, keep_mask=grid_keep)
    else:
        grid_mask = _keep_largest_component(grid_mask)
    if not np.any(grid_mask):
        grid_mask = _elliptical_center_mask(grid_h, grid_w)
    grid_mask = _resolve_diagonal_pinches(grid_mask)

    vertices, uvs, faces = _build_relief_mesh(grid_mask, float(thickness))

    tex_path = out_dir / "source_tex.png"
    obj_path = out_dir / "source_mesh.obj"
    meta_path = out_dir / "meta.json"

    cropped_tex.save(tex_path, format="PNG")

    lines = ["# simpFlow reconstructed relief mesh", "o ReconstructedMesh"]
    lines.extend(f"v {x:.6f} {y:.6f} {z:.6f}" for (x, y, z) in vertices)
    lines.extend(f"vt {u:.6f} {v:.6f}" for (u, v) in uvs)
    for face in faces:
        tokens = " ".join(f"{vi}/{ti}" for (vi, ti) in face)
        lines.append(f"f {tokens}")
    obj_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    meta = {
        "source": src_path.name,
        "width": int(cropped_tex.width),
        "height": int(cropped_tex.height),
        "vertices": len(vertices),
        "faces": len(faces),
        "isolationMethod": iso_info["method"],
        "isolationCoverage": iso_info["coverage"],
    }
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    return {"mesh": str(obj_path), "texture": str(tex_path), "meta": meta}


def _looks_like_obj(data: bytes) -> bool:
    """Return True if raw bytes decode as a plausible Wavefront OBJ payload."""
    if not data:
        return False
    try:
        snippet = data[:8192].decode("utf-8")
    except UnicodeDecodeError:
        return False
    has_vertex = False
    for raw_line in snippet.splitlines()[:80]:
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("<"):
            return False
        if line.startswith("v "):
            parts = line.split()
            if len(parts) >= 4:
                has_vertex = True
                break
    return has_vertex


def _decode_endpoint_payload(response: requests.Response, endpoint_url: str) -> tuple[str, bytes]:
    """Extract `(format, mesh_bytes)` from a JSON or binary reconstruction response."""
    content_type = response.headers.get("Content-Type", "").lower()
    body = response.content
    if not body:
        raise RuntimeError(f"Reconstruction endpoint returned an empty body: {endpoint_url}")

    stripped = body.lstrip()
    if "json" in content_type or stripped.startswith(b"{"):
        try:
            payload = response.json()
        except ValueError as exc:
            raise RuntimeError(
                f"Reconstruction endpoint returned invalid JSON ({endpoint_url}): {exc}"
            ) from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("meshBase64"), str):
            raise RuntimeError(
                "Reconstruction JSON response must include a base64 'meshBase64' string."
            )
        b64_text = payload["meshBase64"].strip()
        if "," in b64_text and b64_text.lower().startswith("data:"):
            b64_text = b64_text.split(",", 1)[1].strip()
        try:
            mesh_bytes = base64.b64decode(b64_text, validate=True)
        except ValueError as exc:
            raise RuntimeError(f"Reconstruction 'meshBase64' is not valid base64: {exc}") from exc
        if not mesh_bytes:
            raise RuntimeError("Decoded 'meshBase64' mesh payload is empty.")

        fmt = str(payload.get("format", "")).strip().lower().lstrip(".")
        if fmt == "glb":
            if len(mesh_bytes) < 4 or mesh_bytes[:4] != b"glTF":
                raise RuntimeError("Decoded GLB payload is missing the 'glTF' magic header.")
            return "glb", mesh_bytes
        if fmt == "obj":
            if not _looks_like_obj(mesh_bytes):
                raise RuntimeError("Decoded OBJ payload does not contain valid vertex lines.")
            return "obj", mesh_bytes
        if len(mesh_bytes) >= 4 and mesh_bytes[:4] == b"glTF":
            return "glb", mesh_bytes
        if _looks_like_obj(mesh_bytes):
            return "obj", mesh_bytes
        raise RuntimeError(
            "Reconstruction JSON response must specify format 'glb' or 'obj' with valid mesh data."
        )

    if len(body) >= 4 and body[:4] == b"glTF":
        return "glb", body
    if "model/obj" in content_type or _looks_like_obj(body):
        if not _looks_like_obj(body):
            raise RuntimeError("Endpoint claimed model/obj but returned invalid OBJ content.")
        return "obj", body
    raise RuntimeError(
        f"Unsupported reconstruction response format from {endpoint_url} "
        f"(Content-Type: {content_type or 'unknown'}); expected binary GLB/OBJ or JSON meshBase64."
    )


def reconstruct_via_endpoint(
    image_path: str | Path,
    output_dir: str | Path,
    endpoint_url: str,
    timeout: float = 120,
) -> dict[str, Any]:
    """Send an image to an HTTP reconstruction endpoint and save the returned mesh.

    Supports direct binary `.glb`/`.obj` responses or JSON responses containing
    `meshBase64` and `format` (`"glb"` or `"obj"`). Writes `source_mesh.<ext>`
    into `output_dir` and returns `{"mesh": str, "texture": None, "meta": {...}}`.
    """
    if not isinstance(endpoint_url, str):
        raise ValueError("endpoint_url must be a string starting with http:// or https://.")
    url = endpoint_url.strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid endpoint_url (must start with http:// or https://): {endpoint_url!r}")

    src_path = Path(image_path)
    out_dir = Path(output_dir)
    if not src_path.is_file():
        raise FileNotFoundError(f"Input image not found: {src_path}")

    mime_type = mimetypes.guess_type(str(src_path))[0] or "application/octet-stream"
    try:
        with src_path.open("rb") as fh:
            response = requests.post(
                url,
                files={"image": (src_path.name, fh, mime_type)},
                timeout=timeout,
            )
    except requests.RequestException as exc:
        raise RuntimeError(
            f"Reconstruction endpoint unreachable or request failed ({url}): {exc}"
        ) from exc

    if response.status_code >= 400:
        snippet = response.text[:240].strip()
        raise RuntimeError(
            f"Reconstruction endpoint returned HTTP {response.status_code} ({url}): {snippet}"
        )

    fmt, mesh_bytes = _decode_endpoint_payload(response, url)
    out_dir.mkdir(parents=True, exist_ok=True)
    mesh_path = out_dir / f"source_mesh.{fmt}"
    mesh_path.write_bytes(mesh_bytes)

    return {"mesh": str(mesh_path), "texture": None, "meta": {"endpoint": url}}
