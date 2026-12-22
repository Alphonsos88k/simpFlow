"""Hint coordinate mapping, client/server hint caps and render pre-upload guards."""
from pathlib import Path
import re
import unittest

import numpy as np

from lib import reconstruct

ROOT = Path(__file__).resolve().parents[1]


class HintMappingTests(unittest.TestCase):
    def test_box_rect_ignores_float_noise_and_clamps(self):
        # 0.7 * 10 == 7.000000000000001 used to ceil to 8 (a 1 px over-crop).
        self.assertEqual(reconstruct._box_to_rect([0.1, 0.3, 0.7, 0.9], 10, 10), (1, 3, 6, 6))
        # Partially covered pixels are included (outward rounding).
        self.assertEqual(reconstruct._box_to_rect([0.15, 0.15, 0.55, 0.55], 10, 10), (1, 1, 5, 5))
        # Full frame and degenerate slivers stay inside bounds with a 2 px minimum.
        self.assertEqual(reconstruct._box_to_rect([0.0, 0.0, 1.0, 1.0], 7, 9), (0, 0, 9, 7))
        x, y, w, h = reconstruct._box_to_rect([0.999, 0.999, 1.0, 1.0], 10, 10)
        self.assertEqual((x + w, y + h), (10, 10))
        self.assertGreaterEqual(min(w, h), 2)

    def test_box_maps_to_same_region_at_every_scale(self):
        box = [0.25, 0.125, 0.75, 0.625]
        for size in (8, 16, 64, 512):
            with self.subTest(size=size):
                x, y, w, h = reconstruct._box_to_rect(box, size, size)
                self.assertEqual((x, y, x + w, y + h),
                                 (size // 4, size // 8, 3 * size // 4, 5 * size // 8))

    def test_circle_is_centred_on_the_clicked_point(self):
        # A centred dab must be symmetric (old round(x * (w - 1)) shifted it by 1 px).
        mask = reconstruct._paint_circles_mask(10, 10, [[0.5, 0.5, 0.0]])
        self.assertTrue(mask.any())
        np.testing.assert_array_equal(mask, mask[::-1, ::-1])
        # Edge-convention centroid matches the requested point at several resolutions.
        for width, height in ((40, 30), (80, 60), (512, 384)):
            with self.subTest(size=(width, height)):
                m = reconstruct._paint_circles_mask(height, width, [[0.25, 0.75, 0.05]])
                ys, xs = np.nonzero(m)
                self.assertAlmostEqual((xs.mean() + 0.5) / width, 0.25, delta=0.5 / width)
                self.assertAlmostEqual((ys.mean() + 0.5) / height, 0.75, delta=0.5 / height)

    def test_edge_dabs_stay_in_bounds(self):
        mask = reconstruct._paint_circles_mask(12, 12, [[0.0, 0.0, 0.1], [1.0, 1.0, 0.1]])
        self.assertTrue(mask[0, 0] and mask[-1, -1])
        self.assertEqual(mask.shape, (12, 12))


class HintCapTests(unittest.TestCase):
    def test_client_cap_matches_server_cap(self):
        source = (ROOT / "src" / "web" / "isolate.js").read_text(encoding="utf-8")
        match = re.search(r"const MAX_HINTS = (\d+);", source)
        self.assertIsNotNone(match)
        self.assertEqual(int(match.group(1)), reconstruct._MAX_HINT_POINTS)

    def test_server_accepts_exactly_the_cap(self):
        dab = [0.5, 0.5, 0.01]
        cap = reconstruct._MAX_HINT_POINTS
        ok = reconstruct.validate_hints({"keep": [dab] * cap, "drop": [dab] * cap})
        self.assertEqual(len(ok["keep"]), cap)
        with self.assertRaises(ValueError):
            reconstruct.validate_hints({"keep": [dab] * (cap + 1)})


class RenderGuardOrderTests(unittest.TestCase):
    def test_custom_image_check_runs_before_subject_upload(self):
        source = (ROOT / "src" / "web" / "app.js").read_text(encoding="utf-8")
        body = source[source.index("async function render(swap)"):]
        guard = body.index("backgroundMode === 'image' && !bgUploadId")
        self.assertLess(guard, body.index("ensureUploaded()"))
        self.assertLess(guard, body.index("ensureMeshUploaded()"))
        self.assertLess(guard, body.index("ensurePivotUploaded()"))


if __name__ == "__main__":
    unittest.main()
