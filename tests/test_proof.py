"""Check the latest pair of equipped and tray renders without launching Blender."""

import json
from pathlib import Path
import struct
import unittest
import zlib

OUTPUT = Path(__file__).resolve().parents[1] / "outputs"


def is_baseline(recipe):
    """Ignore custom models and showcase renders when comparing the two default cap states."""
    square = recipe.get("resolution", 864)
    return (recipe.get("detail") == "Medium"
            and recipe.get("styleId", "courier") == "courier"
            and recipe.get("sourceMode", "courier") == "courier"
            and recipe.get("pose", "neutral") == "neutral"
            and recipe.get("socket", "head_top") == "head_top"
            and recipe.get("widthScale", 1) == recipe.get("heightScale", 1) == 1
            and recipe.get("resolutionX", square) == recipe.get("resolutionY", square) == 864)


def proof_pair():
    """Find two completed Medium runs of the same asset with opposite cap states."""
    recent = {}
    reports = (OUTPUT / "runs").glob("*/report.json")
    for path in sorted(reports, key=lambda p: p.stat().st_mtime_ns, reverse=True):
        recipe = json.loads(path.with_name("recipe.json").read_text(encoding="utf8"))
        if not is_baseline(recipe):
            continue
        key, equipped = recipe["asset"], recipe["equipped"]
        run = path.parent, json.loads(path.read_text(encoding="utf8"))
        if (key, not equipped) in recent:
            return key, {equipped: run, not equipped: recent[key, not equipped]}
        recent.setdefault((key, equipped), run)
    raise unittest.SkipTest("Render the courier with and without its cap first.")


class CourierProof(unittest.TestCase):
    """Verify real saved artifacts from the Phase 0 Blender proof."""

    def png_pixels(self, path, size):
        """Check square Blender PNGs and unpack filtered rows without text metadata."""
        data = path.read_bytes()
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack_from(">II", data, 16), (size, size))
        depth, color = data[24:26]
        self.assertIn(color, (2, 6))  # RGB or RGBA
        self.assertIn(depth, (8, 16))
        offset, compressed = 8, bytearray()
        while offset < len(data):
            length, tag = struct.unpack_from(">I4s", data, offset)
            if tag == b"IDAT":
                compressed.extend(data[offset + 8:offset + 8 + length])
            offset += length + 12
        self.assertEqual(tag, b"IEND")
        pixels = zlib.decompress(compressed)
        channels = 3 if color == 2 else 4
        self.assertEqual(len(pixels), size * (1 + size * channels * depth // 8))
        return pixels

    def test_baked_resnap(self):
        """Compare the two prop states, mesh budgets, checkpoints and 2K maps."""
        key, runs = proof_pair()
        asset = OUTPUT / "assets" / key
        for name in ("dense.blend", "medium.blend"):
            self.assertGreater((asset / name).stat().st_size, 0)
        for name in ("diffuse", "normal", "roughness", "ao"):
            with self.subTest(channel=name):
                self.png_pixels(asset / (name + ".png"), 2048)

        hero, on = runs[True]
        tray, off = runs[False]
        self.assertTrue(on["reused"] or off["reused"])
        self.assertEqual(on["bare"], off["bare"])
        self.assertLess(on["bare"], on["dense"])
        self.assertEqual(off["triangles"], off["bare"])
        self.assertGreaterEqual(off["triangles"], 30_000)
        self.assertLess(off["triangles"], on["triangles"])
        self.assertLessEqual(on["triangles"], 80_000)
        self.assertEqual(on["parent"], "head_top")
        self.assertIsNone(off["parent"])
        for report, expected in ((on, (0, 0, 3.11)), (off, (8, 0, 2.6))):
            for actual, target in zip(report["cap"], expected, strict=True):
                self.assertAlmostEqual(actual, target, places=4)
        self.assertNotEqual(self.png_pixels(hero / "render.png", 864),
                            self.png_pixels(tray / "render.png", 864))


if __name__ == "__main__":
    unittest.main()
