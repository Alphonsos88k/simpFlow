"""Reusable body parts, sized from a few measurements instead of being modeled per picture.

Every function returns bones for `parts.melt`. Coordinates are pixels relative to the body axis:
X right, Y down, Z toward the viewer. Build the side at negative X and mirror it for the other one.
"""

from __future__ import annotations

import numpy as np


def _chain(points, group=0):
    """Join (x, y, z, radius) points into consecutive bones."""
    return [(a[:3], b[:3], a[3], b[3], group) for a, b in zip(points, points[1:])]


def ear(near: float, far: float, top: float, bottom: float, front: float, back: float) -> list:
    """Human ear with a raised rim, a hollow bowl and a lobe.

    `near` and `far` are the X where it meets the head and where it sticks out most. `front` and
    `back` are its Z limits in the side view.
    """
    height, size = bottom - top, (bottom - top) / 32

    def at(out, down, along, radius):
        return (near + out * (far - near), top + down * height, front + along * (back - front), radius * size)

    rim = [at(0.0, 0.32, 0.12, 1.7), at(0.2, 0.12, 0.25, 2.1), at(0.52, 0.07, 0.52, 2.3), at(0.8, 0.15, 0.8, 2.4),
           at(0.86, 0.36, 0.88, 2.4), at(0.74, 0.58, 0.8, 2.3), at(0.5, 0.76, 0.58, 2.3), at(0.3, 0.9, 0.3, 2.9), at(0.08, 0.84, 0.14, 2.3)]
    fold = [at(0.42, 0.27, 0.5, 1.4), at(0.52, 0.46, 0.6, 1.6), at(0.34, 0.68, 0.42, 1.5)]
    bowl = [at(0.12, 0.27, 0.46, 4.4), at(0.2, 0.45, 0.54, 5.2), at(0.14, 0.7, 0.42, 4.4)]
    front_edge = [at(0.04, 0.3, 0.24, 3.0), at(0.06, 0.55, 0.24, 3.4), at(0.06, 0.8, 0.24, 3.0)]
    flap = [at(0.12, 0.5, 0.1, 1.7), at(0.12, 0.6, 0.1, 1.7)]
    plate = [at(0.2, 0.26, 0.4, 3.0), at(0.46, 0.27, 0.68, 3.0), at(0.5, 0.45, 0.72, 3.0), at(0.3, 0.68, 0.52, 3.0)]
    return _chain(rim) + _chain(fold) + _chain(bowl) + _chain(plate) + _chain(front_edge) + _chain(flap)


def hand(wrist, knuckles, tips, thumb, fingers, thickness: float) -> list:
    """Relaxed hand hanging at the side, fingers curling toward the body.

    `wrist` is (x, y, half width, front z, back z) with the z limits read off the side view.
    `knuckles` and `tips` each give the front and the last finger's (x, y): a real hand is turned a
    little, so its fingers fan out instead of lying on top of each other. `thumb` lists three
    (x, y, z) points from its root, `fingers` holds the Z of every finger from the front one back
    and `thickness` a finger's radius. Fingers get narrower where their neighbors leave no room.
    Any number of fingers works, so three-fingered cartoon hands and paws need no special case.
    """
    count = len(fingers)
    spread = np.linspace(0, 1, count)
    arch = np.sin(np.pi * spread) * 0.3 * thickness  # The middle fingers are the longest.
    size = np.interp(spread, [0, 0.4, 0.7, 1], [1, 1, 0.95, 0.84]) * thickness
    fingers = np.asarray(fingers, float)
    room = np.min(np.abs(np.diff(fingers))) / 2 if count > 1 else thickness
    narrow = (1.0, 1.0, max(1.0, thickness / room))
    row = np.outer(1 - spread, knuckles[0]) + np.outer(spread, knuckles[1])
    ends = np.outer(1 - spread, tips[0]) + np.outer(spread, tips[1]) + np.stack([arch / 2, arch], 1)

    x, y, half, front, back = wrist
    middle, palm = (front + back) / 2, row.mean(0)
    oval = (1.0, 1.0, 2 * half / abs(front - back))
    bones = [((x, y - 0.3 * half, middle), (0.5 * (x + palm[0]), 0.5 * (y + palm[1]), 0.5 * (middle + fingers.mean())), half, 0.95 * half, 0, oval)]
    for (kx, ky), z, r in zip(row, fingers, size):
        inside = (0.6 * x + 0.4 * kx, y + 0.25 * (ky - y), 0.6 * middle + 0.4 * z)
        bones.append((inside, (kx, ky - 0.2 * r, z), 1.25 * r, 1.08 * r, 0))
    for number, ((kx, ky), (tx, ty), z, r) in enumerate(zip(row, ends, fingers, size), 1):
        # Fingertips lean toward the middle of the hand.
        lean = 0.12 * (fingers.mean() - z)
        joints = [(0.0, 0.0, 1.0), (0.1, 0.47, 1.0), (0.3, 0.68, 0.93), (0.55, 0.84, 0.92), (1.0, 1.0, 0.76)]
        path = [(kx + a * (tx - kx), ky + d * (ty - ky), z + d * lean, g * r) for a, d, g in joints]
        bones += [(*bone, narrow) for bone in _chain(path, number)]
    root, joint, end = thumb
    ball = (0.5 * (x + root[0]), y + 0.35 * (root[1] - y), 0.5 * (middle + root[2]), 1.4 * thickness)
    bones += _chain([ball, (*root, 1.1 * thickness)])
    return bones + _chain([(*root, 1.05 * thickness), (*joint, 0.86 * thickness), (*end, 0.76 * thickness)], count + 1)
