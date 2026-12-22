"""Exercise /api/isolate, its hints sidecar and the image-sculpt render key without Blender."""
import base64
from contextlib import ExitStack, closing, contextmanager
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import io
import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from lib import reconstruct, runtime
from src import server

BOX = [0.1, 0.05, 0.9, 0.95]
HINTS = {"box": BOX, "keep": [[0.5, 0.4, 0.05]], "drop": [[0.05, 0.05, 0.03]]}
REAL_ISOLATION = all(callable(getattr(reconstruct, name, None))
                     for name in ("validate_hints", "isolate_subject", "cutout_preview"))


def make_png_bytes(size=(96, 128)):
    """Draw an opaque figure on a flat backdrop, like a photo of one person."""
    image = Image.new("RGB", size, (232, 228, 220))
    draw = ImageDraw.Draw(image)
    w, h = size
    draw.ellipse((w * 3 // 8, h // 10, w * 5 // 8, h * 3 // 10), fill=(196, 140, 110))
    draw.rectangle((w // 3, h * 3 // 10, w * 2 // 3, h * 9 // 10), fill=(40, 70, 150))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _unit_number(value, label):
    """Accept a finite 0..1 number like the real normalizer does."""
    if type(value) not in (int, float) or not 0.0 <= value <= 1.0:
        raise ValueError(f"{label} must be a number from 0 to 1")
    return float(value)


def fake_validate_hints(obj):
    """Stand-in for reconstruct.validate_hints with the same contract."""
    if obj is None:
        return {"box": None, "keep": [], "drop": []}
    if not isinstance(obj, dict) or set(obj) - {"box", "keep", "drop"}:
        raise ValueError("Hints must be an object with box, keep and drop")
    box = obj.get("box")
    if box is not None:
        if not isinstance(box, list) or len(box) != 4:
            raise ValueError("box must be [x0, y0, x1, y1]")
        box = [_unit_number(v, "box") for v in box]
        if box[0] >= box[2] or box[1] >= box[3]:
            raise ValueError("box must have positive size")
    points = {}
    for key in ("keep", "drop"):
        items = obj.get(key) or []
        if not isinstance(items, list) or any(not isinstance(p, list) or len(p) != 3 for p in items):
            raise ValueError(f"{key} must be a list of [x, y, r]")
        points[key] = [[_unit_number(v, key) for v in p] for p in items]
    return {"box": box, "keep": points["keep"], "drop": points["drop"]}


def fake_isolate_subject(image_path, hints=None):
    """Return a centred rectangle mask so the endpoint can be checked deterministically."""
    with Image.open(image_path) as image:
        w, h = image.size
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rectangle((w // 4, h // 4, w * 3 // 4 - 1, h * 3 // 4 - 1), fill=255)
    return mask, {"method": "grabcut" if hints else "flood", "coverage": 0.25}


def fake_cutout_preview(image, mask, max_side=512):
    """Apply the mask as alpha, mirroring the real preview's shape."""
    preview = image.convert("RGBA")
    preview.putalpha(mask)
    preview.thumbnail((max_side, max_side))
    return preview


@contextmanager
def stub_isolation():
    """Install the isolation API on lib.reconstruct, whether or not it has landed yet."""
    with (patch.object(reconstruct, "validate_hints", fake_validate_hints, create=True),
          patch.object(reconstruct, "isolate_subject", fake_isolate_subject, create=True),
          patch.object(reconstruct, "cutout_preview", fake_cutout_preview, create=True)):
        yield


@contextmanager
def isolate_server():
    """Run server.Handler on a disposable port with temp uploads and studio state."""
    with tempfile.TemporaryDirectory() as directory, ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as http, \
            ExitStack() as stack:
        root = Path(directory)
        state_dir = root / ".studio"
        state_dir.mkdir()
        output_dir = root / "outputs"
        uploads_dir = output_dir / "uploads"
        for module in (runtime, server):
            for name, value in (("STATE", state_dir), ("RUNTIME_SETTINGS", state_dir / "runtime.json"),
                                ("OUTPUT", output_dir), ("UPLOADS", uploads_dir)):
                stack.enter_context(patch.object(module, name, value))
        stack.enter_context(patch.object(runtime, "SETTINGS", state_dir / "settings.json"))
        for target, name, kwargs in (
                (server, "job", {"new": {}}),
                (server, "latest", {"return_value": None}),
                (server, "blender", {"return_value": "blender"}),
                (server, "blender_version", {"return_value": "4.2.0"}),
                (runtime, "blender_version", {"return_value": "4.2.0"}),
                (server, "blender_installations", {"return_value": []}),
                (server.Handler, "log_request", {}),
                (server.Handler, "log_error", {})):
            stack.enter_context(patch.object(target, name, **kwargs))
        thread = Thread(target=http.serve_forever, args=(0.05,))
        thread.start()
        try:
            yield http.server_address, {"root": root, "state": state_dir,
                                        "output": output_dir, "uploads": uploads_dir}
        finally:
            http.shutdown()
            thread.join()


def http_request(address, method, path, payload=None, headers=None):
    """Send a local API request and return (status, parsed_json_or_bytes)."""
    with closing(HTTPConnection(*address, timeout=10)) as client:
        sent = {"Host": "localhost:8765", **(headers or {})}
        body = None
        if payload is not None:
            sent.setdefault("Content-Type", "application/json")
            body = json.dumps(payload)
        client.request(method, path, body, sent)
        response = client.getresponse()
        raw = response.read()
        ctype = response.getheader("Content-Type", "")
        return response.status, (json.loads(raw) if "application/json" in ctype else raw)


def refused(address, payload, headers=None, reset_status=400):
    """POST to /api/isolate expecting a refusal; a Windows socket reset on an unread body counts as one."""
    try:
        return http_request(address, "POST", "/api/isolate", payload, headers)[0]
    except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
        return 403 if headers and "Origin" in headers else reset_status


def upload_png(address, raw=None):
    """Archive a synthetic PNG through /api/upload and return its assetId."""
    data_url = "data:image/png;base64," + base64.b64encode(raw or make_png_bytes()).decode("ascii")
    status, body = http_request(address, "POST", "/api/upload", {"filename": "person.png", "dataUrl": data_url})
    assert status == 200, body
    return body["assetId"]


def decode_cutout(data_url):
    """Open the cutout data URL as a PIL image."""
    prefix = "data:image/png;base64,"
    assert data_url.startswith(prefix)
    return Image.open(io.BytesIO(base64.b64decode(data_url[len(prefix):])))


class IsolateApiTests(unittest.TestCase):
    """POST /api/isolate validates input, returns a cutout and persists only the hints."""

    def test_happy_path_returns_cutout_and_persists_hints(self):
        """Isolate a synthetic PNG with hints and store the normalized hints beside the upload."""
        with isolate_server() as (address, paths), stub_isolation():
            asset_id = upload_png(address)
            status, body = http_request(address, "POST", "/api/isolate", {"uploadId": asset_id, "hints": HINTS})
            self.assertEqual(status, 200, body)
            self.assertEqual(set(body), {"uploadId", "cutout", "coverage", "method"})
            self.assertEqual(body["uploadId"], asset_id)
            self.assertEqual(body["coverage"], 0.25)
            self.assertEqual(body["method"], "grabcut")
            with decode_cutout(body["cutout"]) as cutout:
                self.assertEqual(cutout.mode, "RGBA")
                self.assertEqual(cutout.size, (96, 128))
                self.assertEqual(cutout.getpixel((0, 0))[3], 0)
                self.assertEqual(cutout.getpixel((48, 64))[3], 255)
            sidecar = paths["uploads"] / f"{asset_id}.isolate.json"
            self.assertEqual(json.loads(sidecar.read_text(encoding="utf8")), fake_validate_hints(HINTS))
            self.assertEqual(sorted(p.name for p in paths["uploads"].iterdir()), [asset_id, sidecar.name])

    def test_null_hints_store_automatic_and_clear_previous(self):
        """Posting null (or omitting hints) stores {} and clears earlier manual hints."""
        with isolate_server() as (address, paths), stub_isolation():
            asset_id = upload_png(address)
            sidecar = paths["uploads"] / f"{asset_id}.isolate.json"
            self.assertEqual(http_request(address, "POST", "/api/isolate",
                                          {"uploadId": asset_id, "hints": HINTS})[0], 200)
            self.assertNotEqual(json.loads(sidecar.read_text(encoding="utf8")), {})
            status, body = http_request(address, "POST", "/api/isolate", {"uploadId": asset_id, "hints": None})
            self.assertEqual(status, 200, body)
            self.assertEqual(body["method"], "flood")
            self.assertEqual(json.loads(sidecar.read_text(encoding="utf8")), {})
            self.assertIsNone(runtime.load_isolate_hints(asset_id))
            self.assertEqual(http_request(address, "POST", "/api/isolate",
                                          {"uploadId": asset_id, "hints": HINTS})[0], 200)
            self.assertEqual(http_request(address, "POST", "/api/isolate", {"uploadId": asset_id})[0], 200)
            self.assertEqual(json.loads(sidecar.read_text(encoding="utf8")), {})

    def test_bad_unknown_and_mesh_upload_ids(self):
        """Malformed IDs and mesh uploads give 400; a well-formed unknown ID gives 404."""
        with isolate_server() as (address, paths), stub_isolation():
            asset_id = upload_png(address)
            obj = base64.b64encode(b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n").decode("ascii")
            status, mesh = http_request(address, "POST", "/api/upload-mesh", {"filename": "tri.obj", "dataBase64": obj})
            self.assertEqual(status, 200, mesh)
            cases = [
                ("../escape.png", 400),
                ("0123456789abcdef.exe", 400),
                ("0123456789ABCDEF.png", 400),
                (f"{asset_id}.isolate.json", 400),
                (123, 400),
                (None, 400),
                ("0123456789abcdef.png", 404),
                (mesh["assetId"], 400),
            ]
            for upload_id, expected in cases:
                with self.subTest(upload_id=upload_id):
                    status, body = http_request(address, "POST", "/api/isolate", {"uploadId": upload_id, "hints": None})
                    self.assertEqual(status, expected, body)
                    self.assertIsInstance(body.get("error"), str)
            for payload in ({"hints": None}, {"uploadId": asset_id, "extra": 1}, [asset_id], "x"):
                with self.subTest(payload=payload):
                    self.assertEqual(http_request(address, "POST", "/api/isolate", payload)[0], 400)
            self.assertFalse(any(p.name.endswith(".isolate.json") for p in paths["uploads"].iterdir()))

    def test_bad_hints_give_400_and_keep_saved_hints(self):
        """Hints rejected by validate_hints never overwrite the last good sidecar."""
        with isolate_server() as (address, paths), stub_isolation():
            asset_id = upload_png(address)
            self.assertEqual(http_request(address, "POST", "/api/isolate",
                                          {"uploadId": asset_id, "hints": HINTS})[0], 200)
            sidecar = paths["uploads"] / f"{asset_id}.isolate.json"
            saved = sidecar.read_text(encoding="utf8")
            for hints in ([1, 2], "box", {"box": [0.9, 0.1, 0.1, 0.9]}, {"box": [0, 0, 2, 1]},
                          {"keep": [[0.5, 0.5]]}, {"paint": []}):
                with self.subTest(hints=hints):
                    status, body = http_request(address, "POST", "/api/isolate", {"uploadId": asset_id, "hints": hints})
                    self.assertEqual(status, 400, body)
                    self.assertIsInstance(body.get("error"), str)
                    self.assertEqual(sidecar.read_text(encoding="utf8"), saved)

    def test_request_guards(self):
        """Cross-origin, non-JSON and oversized bodies are refused before any isolation runs."""
        with isolate_server() as (address, _), stub_isolation(), \
                patch.object(reconstruct, "isolate_subject") as isolate:
            payload = {"uploadId": "0123456789abcdef.png", "hints": None}
            self.assertEqual(refused(address, payload, {"Origin": "http://evil.test"}), 403)
            self.assertEqual(refused(address, payload, {"Content-Type": "text/plain"}), 400)
            huge = {"uploadId": "0123456789abcdef.png", "hints": {"keep": [[0.5, 0.5, 0.01]] * 5000}}
            self.assertEqual(refused(address, huge), 400)
            isolate.assert_not_called()

    def test_sidecar_is_never_served_or_treated_as_upload(self):
        """The hints file is not reachable through /uploads/ and is not a valid upload ID."""
        with isolate_server() as (address, paths), stub_isolation():
            asset_id = upload_png(address)
            self.assertEqual(http_request(address, "POST", "/api/isolate",
                                          {"uploadId": asset_id, "hints": HINTS})[0], 200)
            name = f"{asset_id}.isolate.json"
            self.assertTrue((paths["uploads"] / name).is_file())
            self.assertEqual(http_request(address, "GET", f"/uploads/{name}")[0], 404)
            self.assertEqual(http_request(address, "GET", f"/uploads/{asset_id}")[0], 200)
            with self.assertRaises(ValueError):
                runtime.upload_path(name)
            with self.assertRaises(ValueError):
                runtime.validate_render({"theme": "night", "angle": 0, "equipped": True, "uploadId": name})
            with self.assertRaises(ValueError):
                runtime.isolate_sidecar(name)

    def test_capability_in_studio(self):
        """/api/studio advertises isolate availability and the backing method."""
        with isolate_server() as (address, _), stub_isolation(), \
                patch.object(server, "blender_mcp", return_value={"connected": False}), \
                patch.object(runtime, "_opencv_available", return_value=True):
            status, body = http_request(address, "GET", "/api/studio")
            self.assertEqual(status, 200)
            self.assertEqual(body["isolate"], {"available": True, "method": "grabcut"})
        with patch.object(runtime, "_isolation_module", return_value=None), \
                patch.object(runtime, "_opencv_available", return_value=False):
            self.assertEqual(runtime.isolate_capability(), {"available": False, "method": "flood"})


class IsolateRenderKeyTests(unittest.TestCase):
    """Saved hints reach image_to_3d_obj and the cache key; no sidecar keeps today's key."""

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        root = Path(self._dir.name)
        self.state = root / ".studio"
        self.state.mkdir()
        self.output = root / "outputs"
        self.uploads = self.output / "uploads"
        self.binary = root / "blender.exe"
        self.binary.write_bytes(b"fake blender")
        self.calls = []
        patches = [
            patch.object(runtime, "STATE", self.state),
            patch.object(runtime, "RUNTIME_SETTINGS", self.state / "runtime.json"),
            patch.object(runtime, "OUTPUT", self.output),
            patch.object(runtime, "UPLOADS", self.uploads),
            patch.object(runtime, "blender", return_value=str(self.binary)),
            patch.object(runtime, "subprocess", **{"run.side_effect": self._fake_blender}),
            patch.object(reconstruct, "image_to_3d_obj", self._fake_sculpt),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.addCleanup(self._dir.cleanup)
        self.asset_id = runtime.save_uploaded_image(
            "p.png", "data:image/png;base64," + base64.b64encode(make_png_bytes()).decode("ascii"))["assetId"]

    def _fake_sculpt(self, image_path, output_dir, thickness=0.44, grid_res=112, hints=None):
        """Record the call the way image_to_3d_obj would be invoked."""
        self.calls.append({"output_dir": Path(output_dir), "hints": hints})
        return {"mesh": str(Path(output_dir) / "source_mesh.obj"), "texture": None}

    @staticmethod
    def _fake_blender(args, **_kwargs):
        """Write the files a successful Blender run leaves behind."""
        folder = Path(args[-2]).parent
        (folder / "report.json").write_text("{}", encoding="utf8")
        (folder / "render.png").write_bytes(b"png")

        class Done:
            returncode = 0
        return Done()

    def _render(self):
        """Run one image_sculpt render and return (asset key, recipe)."""
        folder = runtime._render(runtime.validate_render(
            {"theme": "night", "angle": 0, "equipped": True, "sourceMode": "image_sculpt", "uploadId": self.asset_id}))
        recipe = json.loads((folder / "recipe.json").read_text(encoding="utf8"))
        return recipe["asset"], recipe

    def test_sidecar_changes_key_and_reaches_sculpt(self):
        """No sidecar matches the legacy key; saved hints re-key and are passed to the sculpt."""
        with stub_isolation():
            up = runtime.upload_path(self.asset_id)
            legacy = runtime.build_key(str(self.binary), runtime.default_palette(),
                                       source_mode="image_sculpt", upload_file=up)
            key, recipe = self._render()
            self.assertEqual(key, legacy)
            self.assertIsNone(self.calls[-1]["hints"])
            self.assertNotIn("isolateHints", recipe)

            runtime.isolate_upload(self.asset_id, HINTS)
            hinted_key, recipe = self._render()
            normalized = fake_validate_hints(HINTS)
            self.assertNotEqual(hinted_key, legacy)
            self.assertEqual(hinted_key, runtime.build_key(str(self.binary), runtime.default_palette(),
                                                           source_mode="image_sculpt", upload_file=up,
                                                           hints=normalized))
            self.assertEqual(self.calls[-1]["hints"], normalized)
            self.assertEqual(self.calls[-1]["output_dir"].parent.name, hinted_key)
            self.assertEqual(recipe["isolateHints"], normalized)

            moved = dict(normalized, box=[0.2, 0.05, 0.9, 0.95])
            self.assertNotEqual(runtime.build_key(str(self.binary), source_mode="image_sculpt",
                                                  upload_file=up, hints=moved), hinted_key)

            runtime.isolate_upload(self.asset_id, None)
            cleared_key, _ = self._render()
            self.assertEqual(cleared_key, legacy)
            self.assertIsNone(self.calls[-1]["hints"])

    def test_corrupt_or_unsupported_sidecar_keeps_legacy_key(self):
        """A broken sidecar or a sculpt without a hints parameter falls back to automatic."""
        with stub_isolation():
            up = runtime.upload_path(self.asset_id)
            legacy = runtime.build_key(str(self.binary), runtime.default_palette(),
                                       source_mode="image_sculpt", upload_file=up)
            sidecar = runtime.isolate_sidecar(self.asset_id)
            sidecar.write_text('{"box": [5, 5, 1, 1]}', encoding="utf8")
            self.assertEqual(self._render()[0], legacy)
            sidecar.write_text("not json", encoding="utf8")
            self.assertEqual(self._render()[0], legacy)
            sidecar.write_text(json.dumps(HINTS), encoding="utf8")
            with patch.object(reconstruct, "image_to_3d_obj",
                              lambda image_path, output_dir, thickness=0.44, grid_res=112:
                              {"mesh": str(Path(output_dir) / "m.obj")}):
                self.assertEqual(self._render()[0], legacy)

    def test_ai_endpoint_ignores_hints(self):
        """ai_endpoint renders keep their key and never see isolation hints."""
        runtime.write_json(self.state / "runtime.json",
                           dict(runtime.RUNTIME_DEFAULTS, reconstructEndpoint="http://127.0.0.1:9/recon"))
        seen = []

        def fake_endpoint(image_path, output_dir, endpoint, *args, **kwargs):
            seen.append(kwargs)
            return {"mesh": str(Path(output_dir) / "m.obj")}

        with stub_isolation(), patch.object(reconstruct, "reconstruct_via_endpoint", fake_endpoint):
            up = runtime.upload_path(self.asset_id)
            legacy = runtime.build_key(str(self.binary), source_mode="ai_endpoint", upload_file=up)
            runtime.isolate_upload(self.asset_id, HINTS)
            folder = runtime._render(runtime.validate_render(
                {"theme": "night", "angle": 0, "equipped": True, "sourceMode": "ai_endpoint",
                 "uploadId": self.asset_id}))
            recipe = json.loads((folder / "recipe.json").read_text(encoding="utf8"))
            self.assertEqual(recipe["asset"], legacy)
            self.assertNotIn("isolateHints", recipe)
            self.assertEqual(seen, [{}])
            self.assertEqual(self.calls, [])


@unittest.skipUnless(REAL_ISOLATION, "lib.reconstruct isolation API has not landed yet")
class RealIsolationTests(unittest.TestCase):
    """Run the endpoint against the real reconstruct isolation once it exists."""

    def test_real_isolation_round_trip(self):
        """Automatic and boxed isolation both return an RGBA cutout and a sane coverage."""
        with isolate_server() as (address, paths):
            asset_id = upload_png(address)
            for hints in (None, {"box": BOX, "keep": [[0.5, 0.5, 0.05]], "drop": []}):
                with self.subTest(hints=hints):
                    status, body = http_request(address, "POST", "/api/isolate", {"uploadId": asset_id, "hints": hints})
                    self.assertEqual(status, 200, body)
                    self.assertIn(body["method"], ("alpha", "grabcut", "flood", "ellipse"))
                    self.assertIsInstance(body["coverage"], (int, float))
                    self.assertTrue(0.0 <= body["coverage"] <= 1.0)
                    with decode_cutout(body["cutout"]) as cutout:
                        self.assertEqual(cutout.mode, "RGBA")
                        self.assertLessEqual(max(cutout.size), 512)
            sidecar = json.loads((paths["uploads"] / f"{asset_id}.isolate.json").read_text(encoding="utf8"))
            self.assertEqual(sidecar, reconstruct.validate_hints(sidecar))
            status, body = http_request(address, "POST", "/api/isolate",
                                        {"uploadId": asset_id, "hints": {"box": "nope"}})
            self.assertEqual(status, 400, body)

    def test_busy_background_grabcut_and_sculpt(self):
        """Isolate a blocky figure off a sky+grass busy backdrop, apply hints, and sculpt watertight OBJ."""
        w, h = 160, 160
        arr = np.zeros((h, w, 3), dtype=np.uint8)
        for y in range(h):
            if y < 80:
                t = y / 79.0
                arr[y, :, 0] = int(125 + 45 * t)
                arr[y, :, 1] = int(185 + 35 * t)
                arr[y, :, 2] = int(242 - 15 * t)
            else:
                for x in range(w):
                    patch_alt = ((x // 6) + (y // 5)) % 3
                    if patch_alt == 0:
                        arr[y, x] = (54, 128, 48)
                    elif patch_alt == 1:
                        arr[y, x] = (86, 148, 56)
                    else:
                        arr[y, x] = (118, 86, 52)
        busy = Image.fromarray(arr, mode="RGB")
        draw = ImageDraw.Draw(busy)
        draw.rectangle((52, 56, 107, 127), fill=(214, 48, 42), outline=(28, 20, 26), width=2)
        draw.ellipse((60, 28, 99, 60), fill=(242, 204, 152), outline=(28, 20, 26), width=2)

        auto_mask_img, auto_info = reconstruct.isolate_subject(busy, hints=None)
        self.assertEqual(auto_info["method"], "grabcut")
        self.assertTrue(0.10 <= auto_info["coverage"] <= 0.45, auto_info)
        auto_mask = np.asarray(auto_mask_img, dtype=np.uint8)
        for cx, cy in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
            self.assertEqual(int(auto_mask[cy, cx]), 0)
        self.assertTrue(np.all(auto_mask[:4, :] == 0))
        self.assertTrue(np.all(auto_mask[-4:, :] == 0))
        self.assertTrue(np.all(auto_mask[:, :4] == 0))
        self.assertTrue(np.all(auto_mask[:, -4:] == 0))
        self.assertEqual(int(auto_mask[92, 80]), 255)

        hints = {
            "box": [0.30, 0.16, 0.70, 0.82],
            "keep": [[0.86, 0.20, 0.04]],
            "drop": [[0.50, 0.58, 0.06]],
        }
        hint_mask_img, hint_info = reconstruct.isolate_subject(busy, hints=hints)
        self.assertEqual(hint_info["method"], "grabcut")
        hint_mask = np.asarray(hint_mask_img, dtype=np.uint8)
        self.assertFalse(np.array_equal(hint_mask, auto_mask))
        self.assertEqual(int(hint_mask[int(0.20 * h), int(0.86 * w)]), 255)
        self.assertEqual(int(hint_mask[int(0.58 * h), int(0.50 * w)]), 0)

        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            src = tmp / "busy.png"
            busy.save(src, format="PNG")
            out = tmp / "recon"
            res = reconstruct.image_to_3d_obj(src, out, thickness=0.42, grid_res=32, hints=hints)
            obj_path = Path(res["mesh"])
            tex_path = Path(res["texture"])
            meta_path = out / "meta.json"
            for path in (obj_path, tex_path, meta_path):
                self.assertTrue(path.is_file())
                self.assertGreater(path.stat().st_size, 0)

            meta = json.loads(meta_path.read_text(encoding="utf8"))
            self.assertEqual(meta, res["meta"])
            self.assertEqual(meta["isolationMethod"], "grabcut")
            self.assertTrue(0.0 < meta["isolationCoverage"] <= 1.0)
            self.assertGreater(meta["vertices"], 0)
            self.assertGreater(meta["faces"], 0)

            with Image.open(tex_path) as tex:
                self.assertEqual(tex.mode, "RGBA")
                alpha = np.asarray(tex.getchannel("A"), dtype=np.uint8)
                self.assertTrue(np.any(alpha == 0))
                self.assertTrue(np.any(alpha == 255))

            directed_edges = set()
            for line in obj_path.read_text(encoding="utf8").splitlines():
                if line.startswith("f "):
                    verts = [int(tok.split("/")[0]) for tok in line.split()[1:]]
                    for idx, a in enumerate(verts):
                        b = verts[(idx + 1) % len(verts)]
                        directed_edges.add((a, b))
            # Every directed half-edge has an opposite edge in a closed watertight mesh.
            self.assertTrue(directed_edges)
            self.assertTrue(all((b, a) in directed_edges for a, b in directed_edges))


if __name__ == "__main__":
    unittest.main()
