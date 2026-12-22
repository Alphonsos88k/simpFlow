"""Check the parts engine: closed shapes, separate fingers, clean insides and ink rules."""

import importlib.util
import tempfile
import unittest
from collections import Counter
from pathlib import Path

import numpy as np

READY = all(importlib.util.find_spec(name) for name in ("cv2", "scipy"))
if READY:
    from lib import anatomy, parts

SKIN, STROKE = (230, 170, 140), (90, 40, 20)


def sample_hand(thickness=8.0):
    """A hand at the right side whose fingers would overlap if nothing kept them apart."""
    return anatomy.hand(
        wrist=(-60, 20, 14, 18, -18), knuckles=((-56, 55), (-70, 57)), tips=((-42, 85), (-54, 76)),
        thumb=[(-40, 40, 14), (-35, 52, 20), (-32, 64, 22)], fingers=[18, 6, -6, -18], thickness=thickness)


def pieces(quads, used):
    """Count connected groups of faces among the chosen ones."""
    parent = {}

    def find(a):
        while parent.setdefault(a, a) != a:
            a = parent[a]
        return a

    for quad in quads[used]:
        for corner in quad[1:]:
            parent[find(int(corner))] = find(int(quad[0]))
    return len({find(a) for a in list(parent)})


@unittest.skipUnless(READY, "needs opencv-python and scipy")
class PartsTests(unittest.TestCase):
    def assert_closed(self, quads):
        edges = Counter((int(a), int(b)) for quad in quads for a, b in zip(quad, np.roll(quad, -1)))
        self.assertTrue(all(edges[b, a] == count for (a, b), count in edges.items()))

    def test_hand_and_ear_are_closed_and_finite(self):
        ear = anatomy.ear(near=-37, far=-52, top=80, bottom=115, front=8, back=-14)
        for bones in (sample_hand(), ear):
            vertices, quads, space = parts.melt(bones, blend=4.0, step=0.8)
            self.assertTrue(np.isfinite(vertices).all())
            self.assertEqual(len(space), len(vertices))
            self.assert_closed(quads)

    def test_thick_fingers_never_fuse(self):
        for thickness in (6.0, 8.0, 11.0):
            vertices, quads, _ = parts.melt(sample_hand(thickness), blend=5.0, step=0.5)
            # Below the thumb, halfway down the fingers.
            below = (vertices[quads][:, :, 1] > 71).all(1) & (vertices[quads][:, :, 0] < -44).any(1)
            self.assertGreaterEqual(pieces(quads, below), 4, thickness)

    def test_fingers_fan_out_and_the_middle_ones_are_longest(self):
        bones = sample_hand()
        ends = {bone[4]: bone[1] for bone in bones if 1 <= bone[4] <= 4}
        self.assertLess(ends[4][0], ends[1][0])
        self.assertLess(ends[4][1], ends[2][1])

    def make_model(self):
        # Three plain figures; only the side one has strokes, like hair on the outside of an arm.
        picture = np.full((120, 480, 3), 255, np.uint8)
        for center in (80, 240, 400):
            picture[10:110, center - 74:center + 74] = SKIN
        picture[14:106:6, 200:280] = STROKE
        sheet = parts.Sheet(picture)
        everywhere = np.ones(picture.shape[:2], bool)
        return parts.Model(sheet, (80, 240, 400), {"skin": (everywhere,) * 3})

    def test_inside_of_a_limb_does_not_repeat_the_outside_drawing(self):
        model = self.make_model()
        points = np.stack([np.full(400, -45.0), np.linspace(30, 80, 400), np.linspace(-18, 18, 400)], 1)
        tile = model._inside("skin", points, (840, 120, 1080, 320))
        self.assertTrue(np.isfinite(tile).all())
        self.assertLess(np.abs(tile[8:-8] - np.array(SKIN)).max(), 12)

    def test_saved_model_has_named_parts_and_valid_numbers(self):
        model = self.make_model()
        vertices, quads, space = parts.melt(sample_hand(), blend=5.0, step=1.0)
        model.add_mesh(vertices, quads, "skin", name="hand_right", space=space)
        with tempfile.TemporaryDirectory() as folder:
            mesh, texture = model.save(Path(folder))
            text = mesh.read_text(encoding="utf-8")
            self.assertTrue(texture.is_file())
            self.assertTrue((Path(folder) / "ink.json").is_file())
        self.assertIn("hand_right", text)
        self.assertNotIn("nan", text)
        self.assertNotIn("inf", text)


if __name__ == "__main__":
    unittest.main()
