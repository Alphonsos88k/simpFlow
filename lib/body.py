"""Recognize the body plan of a cutout from its outline: blocky, human or neither. No AI model."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PIL import Image

BODY_TYPES = ("auto", "human", "blocky", "round")
SQUARE_HEAD = 0.57  # Share of the head outline that runs straight across or straight down.


@dataclass(frozen=True)
class Body:
    """Row and column landmarks of a standing, front-facing figure, in mask pixels."""

    kind: str
    neck: int  # First row below the head.
    crotch: int  # First row of the legs.
    left: int  # Torso columns, arms excluded.
    right: int
    head_width: int
    bottom: int

    @property
    def width(self) -> int:
        """Torso width without the arms."""
        return self.right - self.left


def _widths(mask: np.ndarray) -> np.ndarray:
    """Smoothed number of filled pixels in each row."""
    size = max(3, mask.shape[0] // 60) | 1
    padded = np.pad(mask.sum(axis=1).astype(float), size // 2, mode="edge")
    return np.convolve(padded, np.ones(size) / size, mode="valid")


def _steepest(widths: np.ndarray, start: float, end: float, sign: int) -> tuple[int, float]:
    """Return the row and size of the largest widening (+1) or narrowing (-1) in a height range."""
    total = len(widths)
    reach = max(2, round(total * 0.025))
    rows = np.arange(max(reach, int(total * start)), min(total - reach, int(total * end)))
    change = sign * (widths[rows + reach] - widths[rows - reach])
    best = int(change.argmax())
    return int(rows[best]), float(change[best])


def _split_row(mask: np.ndarray) -> int | None:
    """Return the row where a gap between two legs starts, if there is one."""
    rows, cols = np.nonzero(mask)
    total, center = mask.shape[0], round(float(np.median(cols)))
    band = max(1, round(np.ptp(cols) * 0.06))
    lower = range(int(total * 0.4), int(total * 0.94))
    gap = np.array([not mask[r, max(0, center - band):center + band + 1].all() for r in lower])
    for i in range(len(gap)):
        if gap[i:].mean() > 0.9:
            return lower[0] + i if len(gap) - i > total * 0.1 else None
    return None


def _squareness(head: np.ndarray) -> float:
    """Return how much of a head outline is horizontal or vertical. Ovals score about 0.3."""
    scale = 200 / head.shape[0]
    small = Image.fromarray(head).resize((max(8, round(head.shape[1] * scale)), 200))
    # The open lower side is the neck, not an outline.
    field = np.pad(np.asarray(small), ((8, 0), (8, 8))).astype(np.float32)
    for axis in (0, 1):
        for _ in range(4):
            padded = np.pad(field, [(1, 1) if n == axis else (0, 0) for n in (0, 1)], mode="edge")
            size = field.shape[axis]
            field = (padded.take(range(size), axis) + padded.take(range(2, size + 2), axis) + 2 * field) / 4
    down, across = np.gradient(field)
    strength = np.hypot(down, across)
    strength[strength < strength.max() / 2] = 0
    strength[-6:] = 0
    angle = np.degrees(np.arctan2(down, across)) % 90
    straight = np.minimum(angle, 90 - angle) < 12
    return float(strength[straight].sum() / max(strength.sum(), 1e-6))


def recognize(mask: np.ndarray, body_type: str = "auto") -> Body | None:
    """Find head, torso and legs. Return None when the outline is not a standing figure."""
    if body_type not in BODY_TYPES:
        raise ValueError(f"Unknown body type: {body_type}")
    if body_type == "round":
        return None
    rows, cols = np.nonzero(mask)
    if not len(rows):
        return None
    top, left = int(rows.min()), int(cols.min())
    figure = mask[top:rows.max() + 1, left:cols.max() + 1]
    height, width = figure.shape
    forced = body_type != "auto"
    if height < 24 or (height < width * 1.25 and not forced):
        return None
    widths = _widths(figure)
    neck, growth = _steepest(widths, 0.08, 0.5, +1)
    while neck > height * 0.08 and widths[neck - 1] < widths[neck]:
        neck -= 1
    crotch, drop = _steepest(widths, 0.45, 0.85, -1)
    split = _split_row(figure)
    if split is not None:
        crotch = split
    legs = figure[min(height - 2, crotch + round(height * 0.04)):int(height * 0.95) + 1]
    leg_cols = np.nonzero(legs.mean(axis=0) > 0.4)[0]
    if not len(leg_cols):
        return None
    span = int(np.ptp(leg_cols)) + 1
    plausible = (growth > 0.1 * width and (split is not None or drop > 0.1 * width)
                 and crotch - neck > height * 0.12 and 0.2 * width < span < 0.95 * width)
    if not plausible and not forced:
        return None

    head = figure[:neck]
    head_cols = np.nonzero(head.any(axis=0))[0]
    head_width = int(np.ptp(head_cols)) + 1
    kind = body_type
    if not forced:
        kind = "blocky" if _squareness(head) > SQUARE_HEAD else "human"
    return Body(kind, top + neck, top + crotch, left + int(leg_cols[0]), left + int(leg_cols[-1]) + 1,
                head_width, top + height)
