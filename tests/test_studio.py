"""Check the host without changing the running studio or calling Blender."""
import base64
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import re
import socket
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import patch
import urllib.error

import numpy as np
from PIL import Image, ImageDraw

from src import server
from lib import storage
from lib.extensions import Extension, load_extension
from lib import mcp_client, reconstruct, runtime, style_compiler
from lib.locking import exclusive

# Run the whole suite in debug mode explicitly so render tests never depend on a live Blender
# MCP add-on or on this checkout's private .studio/settings.json. Gate tests override it locally.
os.environ[runtime.DEBUG_ENV] = "1"


PALETTE = {
    "ink": "#123456",
    "cream": "#ffedcb",
    "orange": "#f07423",
    "accent": "#00abcd",
    "leather": "#875432",
}


@contextmanager
def isolated_server(blender_path="blender", version="4.2.0"):
    """Run server.Handler on a disposable port with temp studio files."""
    with tempfile.TemporaryDirectory() as directory, ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as http:
        root = Path(directory)
        state_dir = root / ".studio"
        state_dir.mkdir(parents=True, exist_ok=True)
        settings_path = state_dir / "settings.json"
        runtime_path = state_dir / "runtime.json"
        output_dir = root / "outputs"
        uploads_dir = output_dir / "uploads"
        with (patch.object(runtime, "STATE", state_dir),
              patch.object(server, "STATE", state_dir),
              patch.object(runtime, "SETTINGS", settings_path),
              patch.object(server, "SETTINGS", settings_path),
              patch.object(runtime, "RUNTIME_SETTINGS", runtime_path),
              patch.object(server, "RUNTIME_SETTINGS", runtime_path),
              patch.object(runtime, "OUTPUT", output_dir),
              patch.object(server, "OUTPUT", output_dir),
              patch.object(runtime, "UPLOADS", uploads_dir),
              patch.object(server, "UPLOADS", uploads_dir),
              patch.object(server, "job", {}),
              patch.object(server, "latest", return_value=None),
              patch.object(server, "blender", return_value=blender_path),
              patch.object(server, "blender_version", return_value=version),
              patch.object(runtime, "blender_version", return_value=version)):
            thread = Thread(target=http.serve_forever, args=(0.05,))
            thread.start()
            try:
                yield http.server_address, {
                    "root": root,
                    "state": state_dir,
                    "settings": settings_path,
                    "runtime": runtime_path,
                    "output": output_dir,
                    "uploads": uploads_dir,
                }
            finally:
                http.shutdown()
                thread.join()


def http_request(address, method, path, payload=None):
    """Send a local API request and return (status, parsed_json_or_bytes)."""
    with closing(HTTPConnection(*address, timeout=4)) as client:
        headers = {"Host": "localhost:8765"}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload)
        client.request(method, path, body, headers)
        response = client.getresponse()
        raw = response.read()
        ctype = response.getheader("Content-Type", "")
        parsed = json.loads(raw) if "application/json" in ctype else raw
        return response.status, parsed


def make_png_bytes(mode="RGBA", size=(64, 64), bg=(0, 0, 0, 0), fg=(45, 110, 220, 255), eye=None):
    """Build a synthetic PNG in memory for segmentation, upload and reconstruction tests."""
    image = Image.new(mode, size, bg)
    draw = ImageDraw.Draw(image)
    w, h = size
    margin_x, margin_y = w // 5, h // 5
    draw.ellipse((margin_x, margin_y, w - margin_x, h - margin_y), fill=fg, outline=(20, 28, 44, 255) if mode == "RGBA" else (20, 28, 44), width=3)
    if eye is not None:
        draw.ellipse((w * 3 // 8, h * 3 // 8, w * 5 // 8, h * 9 // 16), fill=eye)
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def make_data_url(raw_bytes, mime="image/png"):
    """Encode raw image bytes as a base64 data URL."""
    return f"data:{mime};base64,{base64.b64encode(raw_bytes).decode('ascii')}"


class StudioTests(unittest.TestCase):
    """Exercise configuration and local file coordination."""

    def test_read_json_strict_permission_error(self):
        """Re-raise PermissionError when strict=True and return default when strict=False."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_text("{}", encoding="utf8")
            with patch.object(Path, "read_text", side_effect=PermissionError("locked")):
                with self.assertRaises(PermissionError):
                    storage.read_json(path, {"fallback": True}, strict=True)
                self.assertEqual(storage.read_json(path, {"fallback": True}, strict=False), {"fallback": True})

    def test_lock(self):
        """Block a second producer and release after the first exits."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.lock"
            with exclusive(path):
                with self.assertRaises(RuntimeError), exclusive(path):
                    self.fail("Second writer acquired a lock")
            with exclusive(path):
                self.assertTrue(path.exists())

    def test_settings(self):
        """Reject invalid or ambiguous settings before starting any job."""
        value = dict(theme="monokai", angle=-180, equipped=False)
        self.assertEqual(runtime.validate(value), value)
        for override in [dict(angle=True), dict(angle=181), dict(equipped=1), dict(theme="unknown"),
                         dict(angle=float("nan")), dict(binary="path")]:
            with self.assertRaises(ValueError):
                runtime.validate(dict(value, **override))

    def test_missing_blender(self):
        """An invalid explicit executable must not silently pick another install."""
        with tempfile.TemporaryDirectory() as directory, patch.object(runtime, "STATE", Path(directory)), \
                patch.dict(os.environ, BLENDER_PATH="missing-simpflow-test-blender"):
            self.assertIsNone(runtime.blender())
            with self.assertRaisesRegex(RuntimeError, "blender.org/download"):
                runtime.render(dict(theme="night", angle=0, equipped=False))

    def test_templates(self):
        """Resolve the input drawing and matching style on a fresh checkout."""
        for key in ("source", "style"):
            self.assertTrue((storage.ROOT / runtime.DEFAULT[key]).is_file())
        style = json.loads((storage.ROOT / runtime.DEFAULT["style"]).read_text(encoding="utf8"))
        self.assertEqual(style["version"], 1)
        self.assertEqual(len(style["lights"]), 3)

    def test_atomic_render_options(self):
        """Send a real HTTP request on a disposable port, isolating the user's preferences."""
        received = []
        complete = Event()

        def capture(value):
            """Record the exact options delivered to the render thread."""
            received.append(value)
            complete.set()

        with tempfile.TemporaryDirectory() as directory, ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as http:
            path = Path(directory) / "settings.json"
            options = dict(theme="monokai", angle=-42, equipped=False)
            with patch.object(server, "worker", capture), patch.object(server, "SETTINGS", path), \
                    patch.object(runtime, "SETTINGS", path), patch.object(server, "job", {}), \
                    patch.object(server, "blender", return_value="blender"), patch.object(server, "latest", return_value=None):
                thread = Thread(target=http.serve_forever)
                thread.start()
                client = HTTPConnection(*http.server_address, timeout=4)
                try:
                    headers = {"Content-Type": "application/json", "Host": "localhost:8765"}
                    client.request("POST", "/api/render", json.dumps(options), headers)
                    response = client.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(json.load(response)["settings"], options)
                    self.assertTrue(complete.wait(2))
                    self.assertEqual(received, [options])
                finally:
                    client.close()
                    http.shutdown()
                    thread.join()


class RuntimeTests(unittest.TestCase):
    """Validate runtime config, executable discovery, MCP probes, styles and render options."""

    def test_validate_runtime_valid_and_invalid(self):
        """Accept normalized 12-key runtime config and reject malformed ports, hosts, enums, URLs and paths."""
        self.assertEqual(len(runtime.RUNTIME_DEFAULTS), 12)
        raw = dict(
            runtime.RUNTIME_DEFAULTS,
            projectName="  Courier Bot  ",
            blenderPath=' "C:\\Blender\\blender.exe" ',
            mcpCommand=" 'uvx' ",
            mcpArgs=" --stdio ",
            mcpHost="   ",
            mcpPort=9876,
            defaultDetail="High",
            defaultStyle="synthwave",
            defaultEngine="eevee",
            reconstructMode="ai_endpoint",
            reconstructEndpoint="  https://example.local/reconstruct  ",
            ollamaModel="  llama3.2:latest  ",
        )
        normalized = runtime.validate_runtime(raw)
        self.assertEqual(normalized, {
            "projectName": "Courier Bot",
            "blenderPath": "C:\\Blender\\blender.exe",
            "mcpCommand": "uvx",
            "mcpArgs": "--stdio",
            "mcpHost": "127.0.0.1",
            "mcpPort": 9876,
            "defaultDetail": "High",
            "defaultStyle": "synthwave",
            "defaultEngine": "eevee",
            "reconstructMode": "ai_endpoint",
            "reconstructEndpoint": "https://example.local/reconstruct",
            "ollamaModel": "llama3.2:latest",
        })

        bad_cases = [
            None,
            [],
            dict(runtime.RUNTIME_DEFAULTS, extra="nope"),
            {k: v for k, v in runtime.RUNTIME_DEFAULTS.items() if k != "projectName"},
            dict(runtime.RUNTIME_DEFAULTS, mcpPort=0),
            dict(runtime.RUNTIME_DEFAULTS, mcpPort=65536),
            dict(runtime.RUNTIME_DEFAULTS, mcpPort="9876"),
            dict(runtime.RUNTIME_DEFAULTS, mcpPort=True),
            dict(runtime.RUNTIME_DEFAULTS, mcpHost="127.0.0.1 80"),
            dict(runtime.RUNTIME_DEFAULTS, mcpHost="bad host"),
            dict(runtime.RUNTIME_DEFAULTS, defaultDetail="Ultra"),
            dict(runtime.RUNTIME_DEFAULTS, defaultStyle="nonexistent_style"),
            dict(runtime.RUNTIME_DEFAULTS, defaultEngine="workbench"),
            dict(runtime.RUNTIME_DEFAULTS, reconstructMode="cloud"),
            dict(runtime.RUNTIME_DEFAULTS, reconstructEndpoint="ftp://example.local/model"),
            dict(runtime.RUNTIME_DEFAULTS, reconstructEndpoint="not-a-url"),
            dict(runtime.RUNTIME_DEFAULTS, ollamaModel="x" * 129),
            dict(runtime.RUNTIME_DEFAULTS, ollamaModel="bad\nmodel"),
            dict(runtime.RUNTIME_DEFAULTS, blenderPath="C:\\blender\n.exe"),
            dict(runtime.RUNTIME_DEFAULTS, blenderPath="C:\\blender\x00.exe"),
            dict(runtime.RUNTIME_DEFAULTS, mcpCommand="mcp\n.exe"),
            dict(runtime.RUNTIME_DEFAULTS, mcpCommand="mcp\x00.exe"),
            dict(runtime.RUNTIME_DEFAULTS, projectName=""),
            dict(runtime.RUNTIME_DEFAULTS, projectName="   "),
            dict(runtime.RUNTIME_DEFAULTS, projectName="x" * 101),
        ]
        for bad in bad_cases:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                runtime.validate_runtime(bad)

    def test_blender_priority(self):
        """Enforce BLENDER_PATH > saved blenderPath > auto-discovery without silent fallbacks."""
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            env_exe = tmp / "env_blender.exe"
            cfg_exe = tmp / "cfg_blender.exe"
            auto_exe = tmp / "auto_blender.exe"
            for exe in (env_exe, cfg_exe, auto_exe):
                exe.write_text("", encoding="utf8")
            missing_exe = tmp / "missing_blender.exe"
            runtime_path = tmp / "runtime.json"

            clean_env = os.environ.copy()
            clean_env.pop("BLENDER_PATH", None)
            with patch.object(runtime, "RUNTIME_SETTINGS", runtime_path), \
                    patch.object(runtime, "blender_candidates", return_value=[str(auto_exe)]), \
                    patch.dict(os.environ, clean_env, clear=True):
                runtime_path.write_text(json.dumps(dict(runtime.RUNTIME_DEFAULTS, blenderPath="")), encoding="utf8")
                self.assertEqual(runtime.blender(), str(auto_exe))

                runtime_path.write_text(json.dumps(dict(runtime.RUNTIME_DEFAULTS, blenderPath=str(cfg_exe))),
                                        encoding="utf8")
                self.assertEqual(runtime.blender(), str(cfg_exe))

                with patch.dict(os.environ, {"BLENDER_PATH": f'"{env_exe}"'}):
                    self.assertEqual(runtime.blender(), str(env_exe))

                with patch.dict(os.environ, {"BLENDER_PATH": str(missing_exe)}):
                    self.assertIsNone(runtime.blender())

    def test_blender_mcp_socket_and_command(self):
        """Detect live vs closed MCP loopback sockets and report commandFound accurately."""
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            runtime_path = tmp / "runtime.json"
            fake_cmd = tmp / "fake_mcp.exe"
            fake_cmd.write_text("", encoding="utf8")
            clean_env = os.environ.copy()
            clean_env.pop("BLENDER_MCP_HOST", None)
            clean_env.pop("BLENDER_MCP_PORT", None)

            with patch.object(runtime, "RUNTIME_SETTINGS", runtime_path), \
                    patch.dict(os.environ, clean_env, clear=True):
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                    listener.bind(("127.0.0.1", 0))
                    listener.listen(1)
                    open_port = listener.getsockname()[1]
                    open_probe = runtime.blender_mcp(config={
                        "mcpHost": "127.0.0.1",
                        "mcpPort": open_port,
                        "mcpCommand": str(fake_cmd),
                        "mcpArgs": "--stdio",
                    })
                self.assertTrue(open_probe["connected"])
                self.assertEqual(open_probe["host"], "127.0.0.1")
                self.assertEqual(open_probe["port"], open_port)
                self.assertTrue(open_probe["commandFound"])
                self.assertEqual(open_probe["commandPath"], str(fake_cmd))
                self.assertEqual(open_probe["args"], "--stdio")

                closed_probe = runtime.blender_mcp(config={
                    "mcpHost": "127.0.0.1",
                    "mcpPort": open_port,
                    "mcpCommand": "missing-simpflow-mcp-cmd",
                })
                self.assertFalse(closed_probe["connected"])
                self.assertFalse(closed_probe["commandFound"])
                self.assertIsNone(closed_probe["commandPath"])

    def test_available_styles(self):
        """List courier first and discover all 20 built-in style presets with valid category and v1 JSON."""
        styles = runtime.available_styles()
        ids = [item["id"] for item in styles]
        self.assertEqual(ids[0], "courier")
        self.assertEqual(len(styles), 20)
        for required in ("courier", "pixar_sss", "synthwave", "realism", "cel_anime", "flat_2d",
                         "golden_hour", "hologram_scifi", "bronze_statue", "claymation", "film_noir",
                         "vaporwave_marble"):
            self.assertIn(required, ids)
        valid_categories = {"Studio", "Stylized", "Sculpture & Craft", "Cinematic & Sci-Fi", "Custom"}
        for item in styles:
            self.assertIn(item["category"], valid_categories)
            style_path = storage.ROOT / item["path"]
            self.assertTrue(style_path.is_file())
            data = json.loads(style_path.read_text(encoding="utf8"))
            self.assertEqual(data["version"], 1)

    def test_validate_render_pro_and_two_pockets(self):
        """Validate 4K/pro camera/lighting/export fields and enforce two-pocket mutual exclusion."""
        minimal = {"theme": "night", "angle": 18, "equipped": True}
        pro = {
            **minimal,
            "resolutionX": 3840,
            "resolutionY": 2160,
            "samples": 512,
            "cameraType": "persp",
            "focalLength": 85,
            "dofEnabled": True,
            "dofFstop": 2.0,
            "transparentBg": True,
            "showBackdrop": False,
            "showPlinth": False,
            "outputFormat": "PNG16",
            "sharpen": 0.3,
            "lightIntensity": 1.5,
            "rimIntensity": 2.0,
            "lightYaw": 45,
            "maxBounces": 12,
            "adaptiveThreshold": 0.005,
            "denoise": True,
            "qualityPreset": "ultra",
            "colorLook": "High Contrast",
        }
        self.assertEqual(runtime.validate_render(pro), pro)

        courier = runtime.validate_render({**minimal, "uploadId": ""})
        self.assertNotIn("uploadId", courier, "empty uploadId means the built-in courier")
        with self.assertRaises(ValueError):
            runtime.validate_render({**minimal, "uploadId": "../escape"})

        four_k_sq = {**minimal, "resolutionX": 4096, "resolutionY": 4096}
        self.assertEqual(runtime.validate_render(four_k_sq)["resolutionX"], 4096)

        for bad in (
            {**minimal, "resolutionX": 4097},
            {**minimal, "samples": 513},
            {**minimal, "outputFormat": "BMP"},
            {**minimal, "cameraType": "fish"},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                runtime.validate_render(bad)

        tweak = [{"name": "Soft rim", "weight": 60}]
        pivot = [{"name": "New silhouette", "weight": 100}]
        self.assertEqual(
            runtime.validate_render({**minimal, "directionMode": "tweak", "tweakImages": tweak})["directionMode"],
            "tweak",
        )
        self.assertEqual(
            runtime.validate_render({**minimal, "directionMode": "pivot", "pivotImages": pivot})["directionMode"],
            "pivot",
        )
        for bad_pocket in (
            {**minimal, "tweakImages": tweak, "pivotImages": pivot},
            {**minimal, "directionMode": "pivot", "tweakImages": tweak},
            {**minimal, "directionMode": "tweak", "pivotImages": pivot},
        ):
            with self.subTest(bad_pocket=bad_pocket), self.assertRaises(ValueError):
                runtime.validate_render(bad_pocket)

    def test_validate_render_minimal_and_extended(self):
        """Preserve exact minimal keys while validating optional extended render options."""
        minimal = {"theme": "night", "angle": 0, "equipped": True}
        self.assertEqual(runtime.validate_render(minimal), minimal)

        with_palette = dict(minimal, palette={k: v.upper() for k, v in PALETTE.items()})
        validated_palette = runtime.validate_render(with_palette)
        self.assertEqual(set(validated_palette), {"theme", "angle", "equipped", "palette"})
        self.assertEqual(validated_palette["palette"], PALETTE)

        extended = {
            "theme": "monokai",
            "angle": 22.5,
            "equipped": False,
            "palette": PALETTE,
            "detail": "Low",
            "style": "synthwave",
            "engine": "eevee",
            "socket": "neck",
            "pose": "cheer",
            "elevation": -20.0,
            "scale": 8.5,
            "resolution": 512,
            "samples": 8,
            "exposure": 3.0,
            "widthScale": 0.7,
            "heightScale": 1.4,
            "prompt": "Line one\nLine two",
            "projectName": "Neon Courier",
        }
        self.assertEqual(runtime.validate_render(extended), extended)

        bad_cases = [
            dict(minimal, unknownField=1),
            dict(minimal, detail="Ultra"),
            dict(minimal, style="missing_style"),
            dict(minimal, engine="luxcore"),
            dict(minimal, socket="foot_L"),
            dict(minimal, pose="sit"),
            dict(minimal, elevation=-20.1),
            dict(minimal, elevation=45.1),
            dict(minimal, elevation=float("nan")),
            dict(minimal, elevation=True),
            dict(minimal, scale=2.4),
            dict(minimal, scale=8.6),
            dict(minimal, resolution=255),
            dict(minimal, resolution=4097),
            dict(minimal, resolution=512.0),
            dict(minimal, resolution=True),
            dict(minimal, samples=0),
            dict(minimal, samples=513),
            dict(minimal, samples=8.0),
            dict(minimal, samples=False),
            dict(minimal, exposure=-3.1),
            dict(minimal, exposure=3.1),
            dict(minimal, widthScale=0.69),
            dict(minimal, widthScale=1.41),
            dict(minimal, heightScale=0.69),
            dict(minimal, heightScale=1.41),
            dict(minimal, prompt="x" * 1001),
            dict(minimal, prompt="bad\x00prompt"),
            dict(minimal, prompt=123),
            dict(minimal, projectName="x" * 101),
            dict(minimal, projectName="   "),
            dict(minimal, projectName="bad\nname"),
            dict(minimal, projectName="bad\rname"),
            dict(minimal, projectName="bad\x00name"),
            dict(minimal, sourceMode="magic"),
            dict(minimal, uploadId="../escape.png"),
            dict(minimal, uploadId="0123456789abcdef.exe"),
            dict(minimal, customStyle="x" * 601),
            dict(minimal, customStyle="bad\x00style"),
            dict(minimal, influences="not-a-list"),
            dict(minimal, influences=[{"name": f"ref{i}", "weight": 10} for i in range(9)]),
            dict(minimal, influences=[{"name": "   ", "weight": 50}]),
            dict(minimal, influences=[{"name": "Pixar"}]),
            dict(minimal, influences=[{"name": "Pixar", "weight": 101}]),
            dict(minimal, influences=[{"name": "Pixar", "weight": -1}]),
            dict(minimal, influences=[{"name": "Pixar", "weight": True}]),
            dict(minimal, influences=[{"name": "Pixar", "weight": float("nan")}]),
        ]
        for bad in bad_cases:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                runtime.validate_render(bad)

        upgrade = {
            **minimal,
            "sourceMode": "image_sculpt",
            "uploadId": "0123456789abcdef.png",
            "style": "custom",
            "customStyle": "moody golden hour claymation",
            "influences": [{"name": " Pixar ", "weight": 60}, {"name": "Clay", "weight": 40.5}],
        }
        validated_upgrade = runtime.validate_render(upgrade)
        self.assertEqual(validated_upgrade["sourceMode"], "image_sculpt")
        self.assertEqual(validated_upgrade["uploadId"], "0123456789abcdef.png")
        self.assertEqual(validated_upgrade["style"], "custom")
        self.assertEqual(validated_upgrade["customStyle"], "moody golden hour claymation")
        self.assertEqual(validated_upgrade["influences"],
                         [{"name": "Pixar", "weight": 60.0}, {"name": "Clay", "weight": 40.5}])

    def test_upload_image_mesh_and_traversal(self):
        """Archive valid image/mesh uploads content-addressed and reject malformed or traversal IDs."""
        with tempfile.TemporaryDirectory() as directory:
            uploads_dir = Path(directory) / "uploads"
            png_bytes = make_png_bytes(mode="RGBA", size=(48, 32))
            obj_bytes = b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"
            with patch.object(runtime, "UPLOADS", uploads_dir):
                img_meta = runtime.save_uploaded_image(r"C:\tmp\star.png", make_data_url(png_bytes))
                self.assertRegex(img_meta["assetId"], r"^[0-9a-f]{16}\.png$")
                self.assertEqual(img_meta["filename"], "star.png")
                self.assertEqual((img_meta["width"], img_meta["height"]), (48, 32))
                self.assertEqual(img_meta["url"], f"/uploads/{img_meta['assetId']}")
                self.assertEqual(runtime.upload_path(img_meta["assetId"]).read_bytes(), png_bytes)

                mesh_meta = runtime.save_uploaded_mesh(r"dir\tri.obj", base64.b64encode(obj_bytes).decode("ascii"))
                self.assertRegex(mesh_meta["assetId"], r"^[0-9a-f]{16}\.obj$")
                self.assertEqual(mesh_meta["filename"], "tri.obj")
                self.assertEqual(runtime.upload_path(mesh_meta["assetId"]).read_bytes(), obj_bytes)

                with self.assertRaises(ValueError):
                    runtime.save_uploaded_image("bad.png", "not-a-data-url")
                with self.assertRaises(ValueError):
                    runtime.save_uploaded_image("spoof.png", make_data_url(b"not png bytes"))
                with self.assertRaises(ValueError):
                    runtime.save_uploaded_mesh("bad.exe", base64.b64encode(obj_bytes).decode("ascii"))
                with self.assertRaises(ValueError):
                    runtime.save_uploaded_mesh("empty.obj", base64.b64encode(b"# no verts\n").decode("ascii"))
                with self.assertRaises(ValueError):
                    runtime.save_uploaded_mesh("bin.obj", base64.b64encode(b"v 0 0 0\x00").decode("ascii"))

                for bad_id in ("../../secret.png", f"../{img_meta['assetId']}", "invalid.png",
                               "0123456789abcdef.png", ""):
                    with self.subTest(bad_id=bad_id), self.assertRaises(ValueError):
                        runtime.upload_path(bad_id)

    def test_background_swapper_validation_and_recipe(self):
        """Validate backgroundMode/colors/bgUploadId, precedence and studio() hydration."""
        minimal = {"theme": "night", "angle": 0, "equipped": True}
        self.assertEqual(runtime.validate_render(minimal), minimal)

        for mode in ("studio", "solid", "gradient", "transparent"):
            with self.subTest(mode=mode):
                validated = runtime.validate_render({**minimal, "backgroundMode": mode})
                self.assertEqual(validated["backgroundMode"], mode)

        for missing_bg in (
            {**minimal, "backgroundMode": "image"},
            {**minimal, "backgroundMode": "image", "bgUploadId": ""},
        ):
            with self.subTest(missing_bg=missing_bg), self.assertRaisesRegex(ValueError, "Choose a background image"):
                runtime.validate_render(missing_bg)

        for bad in (
            {**minimal, "backgroundMode": "video"},
            {**minimal, "bgColor": "#123"},
            {**minimal, "bgColor": "blue"},
            {**minimal, "bgColor": "#12345g"},
            {**minimal, "bgColorTop": "#123456\n"},
            {**minimal, "bgColorTop": 123456},
            {**minimal, "bgUploadId": "../escape.png"},
            {**minimal, "bgUploadId": "not-an-id.png"},
            {**minimal, "bgUploadId": 42},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                runtime.validate_render(bad)

        colors = runtime.validate_render({**minimal, "bgColor": "#1B2030", "bgColorTop": "#0F1320", "bgUploadId": ""})
        self.assertEqual(colors["bgColor"], "#1b2030")
        self.assertEqual(colors["bgColorTop"], "#0f1320")
        self.assertEqual(colors["bgUploadId"], "")

        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            state_dir = tmp / ".studio"
            output_dir = tmp / "outputs"
            uploads_dir = output_dir / "uploads"
            fake_blender = tmp / "fake_blender.exe"
            fake_blender.write_text("", encoding="utf8")
            png_bytes = make_png_bytes(mode="RGBA", size=(16, 16))
            obj_bytes = b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"

            def fake_run(cmd, **_kwargs):
                """Stub Blender by creating minimal report.json and render.png beside recipe.json."""
                recipe_path = Path(cmd[cmd.index("--") + 1])
                run_dir = recipe_path.parent
                (run_dir / "report.json").write_text(json.dumps({"triangles": 100}), encoding="utf8")
                (run_dir / "render.png").write_bytes(png_bytes)
                return type("Proc", (), {"returncode": 0})()

            with patch.object(runtime, "STATE", state_dir), \
                    patch.object(runtime, "OUTPUT", output_dir), \
                    patch.object(runtime, "UPLOADS", uploads_dir), \
                    patch.object(runtime, "blender", return_value=str(fake_blender)), \
                    patch.object(runtime.subprocess, "run", side_effect=fake_run):
                img_id = runtime.save_uploaded_image("sky.png", make_data_url(png_bytes))["assetId"]
                mesh_id = runtime.save_uploaded_mesh("box.obj", base64.b64encode(obj_bytes).decode("ascii"))["assetId"]

                # Valid image upload passes in image mode; missing or non-image upload fails.
                ok_img = runtime.validate_render({**minimal, "backgroundMode": "image", "bgUploadId": img_id})
                self.assertEqual(ok_img["bgUploadId"], img_id)
                # Upload IDs are minted lowercase; mixed-case copies normalize to the stored key.
                upper_img = runtime.validate_render(
                    {**minimal, "backgroundMode": "image", "bgUploadId": f" {img_id.upper()} "})
                self.assertEqual(upper_img["bgUploadId"], img_id)
                for bad_img in (
                    {**minimal, "backgroundMode": "image", "bgUploadId": mesh_id},
                    {**minimal, "backgroundMode": "image", "bgUploadId": "0123456789abcdef.png"},
                ):
                    with self.subTest(bad_img=bad_img), self.assertRaises(ValueError):
                        runtime.validate_render(bad_img)

                base_key = runtime.build_key(str(fake_blender))
                default_run = runtime.render(minimal)
                default_recipe = json.loads((default_run / "recipe.json").read_text(encoding="utf8"))
                self.assertEqual(default_recipe["backgroundMode"], "studio")
                self.assertEqual(default_recipe["bgColor"], "#1b2030")
                self.assertEqual(default_recipe["bgColorTop"], "#0f1320")
                self.assertEqual(default_recipe["bgUploadId"], "")
                self.assertEqual(default_recipe["bgImagePath"], "")
                self.assertFalse(default_recipe["transparentBg"])
                self.assertEqual(default_recipe["asset"], base_key)

                # backgroundMode='transparent' forces transparentBg=True.
                trans_run = runtime.render({**minimal, "backgroundMode": "transparent", "transparentBg": False})
                trans_recipe = json.loads((trans_run / "recipe.json").read_text(encoding="utf8"))
                self.assertEqual(trans_recipe["backgroundMode"], "transparent")
                self.assertTrue(trans_recipe["transparentBg"])

                # Legacy transparentBg=True promotes backgroundMode='transparent'.
                legacy_trans = runtime.render({**minimal, "transparentBg": True})
                legacy_recipe = json.loads((legacy_trans / "recipe.json").read_text(encoding="utf8"))
                self.assertEqual(legacy_recipe["backgroundMode"], "transparent")
                self.assertTrue(legacy_recipe["transparentBg"])

                # Explicit non-transparent backgroundMode wins over transparentBg=True.
                solid_wins = runtime.render({**minimal, "backgroundMode": "solid", "transparentBg": True})
                solid_recipe = json.loads((solid_wins / "recipe.json").read_text(encoding="utf8"))
                self.assertEqual(solid_recipe["backgroundMode"], "solid")
                self.assertFalse(solid_recipe["transparentBg"])

                # Image mode resolves bgImagePath without changing the baked character cache key.
                img_run = runtime.render({
                    **minimal,
                    "backgroundMode": "image",
                    "bgColor": "#AABBCC",
                    "bgColorTop": "#112233",
                    "bgUploadId": img_id,
                })
                img_recipe = json.loads((img_run / "recipe.json").read_text(encoding="utf8"))
                self.assertEqual(img_recipe["backgroundMode"], "image")
                self.assertEqual(img_recipe["bgColor"], "#aabbcc")
                self.assertEqual(img_recipe["bgColorTop"], "#112233")
                self.assertEqual(img_recipe["bgUploadId"], img_id)
                self.assertEqual(img_recipe["bgImagePath"], str(runtime.upload_path(img_id)))
                self.assertFalse(img_recipe["transparentBg"])
                self.assertEqual(img_recipe["asset"], base_key)

                # Non-image mode leaves bgImagePath empty even if bgUploadId is remembered.
                studio_with_id = runtime.render({**minimal, "backgroundMode": "studio", "bgUploadId": img_id})
                studio_recipe = json.loads((studio_with_id / "recipe.json").read_text(encoding="utf8"))
                self.assertEqual(studio_recipe["bgImagePath"], "")
                self.assertEqual(studio_recipe["bgUploadId"], img_id)

                # server.studio() hydrates background fields from recipe.json and defaults legacy recipes.
                with patch.object(server, "STATE", state_dir), \
                        patch.object(server, "OUTPUT", output_dir), \
                        patch.object(server, "job", {}), \
                        patch.object(server, "blender", return_value=str(fake_blender)), \
                        patch.object(server, "blender_version", return_value="4.2.0"), \
                        patch.object(server, "blender_installations", return_value=[]), \
                        patch.object(server, "blender_mcp", return_value=dict(MCP_DOWN)), \
                        patch.object(server, "latest", return_value=img_run / "render.png"):
                    hydrated = server.studio()["job"]["rendered"]
                    self.assertEqual(hydrated["backgroundMode"], "image")
                    self.assertEqual(hydrated["bgColor"], "#aabbcc")
                    self.assertEqual(hydrated["bgColorTop"], "#112233")
                    self.assertEqual(hydrated["bgUploadId"], img_id)

                legacy_dir = output_dir / "runs" / "20261218-150000-abcdef"
                legacy_dir.mkdir(parents=True, exist_ok=True)
                (legacy_dir / "render.png").write_bytes(png_bytes)
                (legacy_dir / "report.json").write_text(json.dumps({"triangles": 50}), encoding="utf8")
                (legacy_dir / "recipe.json").write_text(json.dumps({"angle": 0, "equipped": True}), encoding="utf8")
                with patch.object(server, "STATE", state_dir), \
                        patch.object(server, "OUTPUT", output_dir), \
                        patch.object(server, "job", {}), \
                        patch.object(server, "blender", return_value=str(fake_blender)), \
                        patch.object(server, "blender_version", return_value="4.2.0"), \
                        patch.object(server, "blender_installations", return_value=[]), \
                        patch.object(server, "blender_mcp", return_value=dict(MCP_DOWN)), \
                        patch.object(server, "latest", return_value=legacy_dir / "render.png"):
                    defaulted = server.studio()["job"]["rendered"]
                    self.assertEqual(defaulted["backgroundMode"], "studio")
                    self.assertEqual(defaulted["bgColor"], "#1b2030")
                    self.assertEqual(defaulted["bgColorTop"], "#0f1320")
                    self.assertEqual(defaulted["bgUploadId"], "")


class ReconstructTests(unittest.TestCase):
    """Exercise foreground segmentation and relief OBJ reconstruction without Blender."""

    def test_segment_and_image_to_3d_obj_rgba_and_rgb(self):
        """Produce valid watertight OBJ, PNG texture and meta.json for RGBA and RGB inputs."""
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            rgba_bytes = make_png_bytes(mode="RGBA", size=(64, 64), bg=(0, 0, 0, 0), fg=(45, 110, 220, 255))
            rgb_bytes = make_png_bytes(mode="RGB", size=(64, 64), bg=(255, 255, 255),
                                       fg=(45, 110, 220), eye=(255, 255, 255))
            for label, raw in (("rgba", rgba_bytes), ("rgb", rgb_bytes)):
                with self.subTest(label=label):
                    img_path = tmp / f"{label}.png"
                    img_path.write_bytes(raw)
                    with Image.open(img_path) as opened:
                        mask = reconstruct.segment_foreground(opened)
                    self.assertEqual(mask.shape, (64, 64))
                    self.assertEqual(mask.dtype, np.bool_)
                    self.assertTrue(bool(mask[32, 32]))
                    self.assertFalse(bool(mask[0, 0]))

                    out_dir = tmp / f"out_{label}"
                    result = reconstruct.image_to_3d_obj(img_path, out_dir, thickness=0.42, grid_res=28)
                    obj_path = Path(result["mesh"])
                    tex_path = Path(result["texture"])
                    meta_path = out_dir / "meta.json"
                    for path in (obj_path, tex_path, meta_path):
                        self.assertTrue(path.is_file())
                        self.assertGreater(path.stat().st_size, 0)

                    meta = json.loads(meta_path.read_text(encoding="utf8"))
                    self.assertEqual(meta, result["meta"])
                    self.assertGreater(meta["vertices"], 0)
                    self.assertGreater(meta["faces"], 0)

                    lines = obj_path.read_text(encoding="utf8").splitlines()
                    verts = [line for line in lines if line.startswith("v ")]
                    uvs = [line for line in lines if line.startswith("vt ")]
                    faces = [line for line in lines if line.startswith("f ")]
                    self.assertEqual(len(verts), meta["vertices"])
                    self.assertEqual(len(faces), meta["faces"])
                    self.assertGreater(len(uvs), 0)
                    self.assertGreaterEqual(min(float(v.split()[3]) for v in verts), 0.0)


class StyleCompilerTests(unittest.TestCase):
    """Exercise natural-language style compilation, validation, fallback and saving."""

    def test_compile_style_description_modes_colors_and_overrides(self):
        """Generate valid v1 recipes honoring shading modes, colors and no-outline overrides."""
        clay = style_compiler.compile_style_description(
            "moody golden hour claymation miniature with warm gold rim light and dark olive backdrop"
        )
        style_compiler.validate_style_recipe(clay)
        self.assertEqual(clay["version"], 1)
        # 'miniature' takes precedence over 'claymation' in _MODE_RULES.
        self.assertEqual(clay["shading"]["mode"], "maquette")
        self.assertGreater(clay["shading"]["subsurface"], 0.0)
        self.assertGreaterEqual(clay["shading"]["roughness"], 0.8)
        self.assertEqual(clay["shading"]["metallic"], 0.0)

        chrome = style_compiler.compile_style_description("glossy crimson chrome realism product render")
        style_compiler.validate_style_recipe(chrome)
        self.assertEqual(chrome["shading"]["mode"], "realism")
        self.assertGreater(chrome["shading"]["metallic"], 0.0)
        self.assertGreater(chrome["shading"]["clearcoat"], 0.0)

        cel = style_compiler.compile_style_description("cel anime neon city no outline with cyan rim light")
        style_compiler.validate_style_recipe(cel)
        self.assertEqual(cel["shading"]["mode"], "cel")
        self.assertEqual(cel["shading"]["outline"], 0.0)
        self.assertGreater(cel["shading"]["bloom"], 0.0)
        self.assertTrue(cel["shading"]["trimEmissive"])
        rim_lamp = next(lamp for lamp in cel["lights"] if lamp["name"] == "Rim")
        self.assertEqual(rim_lamp["color"], "#26e8ff")

        flat = style_compiler.compile_style_description("flat 2d graphic sticker without outlines")
        style_compiler.validate_style_recipe(flat)
        self.assertEqual(flat["shading"]["mode"], "flat")
        self.assertEqual(flat["shading"]["outline"], 0.0)

        with self.assertRaises(ValueError):
            style_compiler.compile_style_description("   ")

    def test_compile_style_ollama_unreachable_fallback(self):
        """Fall back cleanly to the deterministic compiler when Ollama cannot be reached."""
        with patch.object(style_compiler.urllib.request, "urlopen",
                          side_effect=urllib.error.URLError("connection refused")):
            recipe = style_compiler.compile_style_description(
                "cyber neon synthwave arcade",
                name="Arcade Neon",
                ollama_model="llama3",
                ollama_url="http://127.0.0.1:11434",
            )
        style_compiler.validate_style_recipe(recipe)
        self.assertEqual(recipe["name"], "Arcade Neon")
        # 'arcade' takes precedence over 'synthwave' in _MODE_RULES.
        self.assertEqual(recipe["shading"]["mode"], "retro")

    def test_save_custom_style_in_temp_dir(self):
        """Atomically persist validated custom_<slug>.json presets inside the target directory."""
        recipe = style_compiler.compile_style_description("warm pastel ceramic toy")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            saved = style_compiler.save_custom_style(recipe, target, name="Pastel Ceramic!")
            self.assertEqual(saved["id"], "custom_pastel_ceramic")
            self.assertEqual(saved["name"], "Pastel Ceramic!")
            self.assertEqual(saved["path"], "config/styles/custom_pastel_ceramic.json")
            written = target / "custom_pastel_ceramic.json"
            self.assertTrue(written.is_file())
            style_compiler.validate_style_recipe(json.loads(written.read_text(encoding="utf8")))
            self.assertEqual(list(target.glob("*.tmp")), [])

    def test_olive_backdrop_token(self):
        """Recognize the olive color token and tint the compiled backdrop set colors."""
        self.assertEqual(style_compiler._COLOR_TOKENS["olive"], "#556b2f")
        baseline = style_compiler.compile_style_description("warm claymation on a dark backdrop")
        olive = style_compiler.compile_style_description("warm claymation on a dark olive backdrop")
        style_compiler.validate_style_recipe(olive)
        self.assertEqual(olive["shading"]["mode"], "clay")
        self.assertNotEqual(olive["set"]["arch"], baseline["set"]["arch"])
        self.assertNotEqual(olive["set"]["sweep"], baseline["set"]["sweep"])
        arch_r, arch_g, arch_b = style_compiler._hex_to_rgb(olive["set"]["arch"])
        base_r, base_g, base_b = style_compiler._hex_to_rgb(baseline["set"]["arch"])
        # Olive (#556b2f) lifts green relative to red/blue compared to the warm dark baseline.
        self.assertGreater(arch_g - arch_b, base_g - base_b)

    def test_compile_style_extended_modes(self):
        """Map hologram, cast bronze, claymation, film noir and marble to distinct v1 shading modes."""
        for phrase, expected_mode in (
            ("hologram", "hologram"),
            ("cast bronze", "metallic_statue"),
            ("claymation", "clay"),
            ("film noir", "monochrome"),
            ("marble", "marble"),
        ):
            with self.subTest(phrase=phrase):
                recipe = style_compiler.compile_style_description(phrase)
                style_compiler.validate_style_recipe(recipe)
                self.assertEqual(recipe["version"], 1)
                self.assertEqual(recipe["shading"]["mode"], expected_mode)


class McpClientTests(unittest.TestCase):
    """Test Blender MCP TCP addon client against a local loopback mock server."""

    def test_addon_commands_inspect_and_push_scene(self):
        """Handle keep-open JSON replies, error status, get_scene_info and Windows path escaping."""
        requests_seen = []
        stop = Event()

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(4)
            listener.settimeout(0.2)
            port = listener.getsockname()[1]

            def serve_mock():
                """Respond to newline-delimited Blender addon JSON requests."""
                while not stop.is_set():
                    try:
                        conn, _ = listener.accept()
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    with conn:
                        data = b""
                        while b"\n" not in data:
                            chunk = conn.recv(4096)
                            if not chunk:
                                break
                            data += chunk
                        if not data:
                            continue
                        req = json.loads(data.decode("utf8"))
                        requests_seen.append(req)
                        cmd = req.get("type")
                        if cmd == "get_scene_info":
                            reply = {"status": "success", "result": {"name": "Scene", "objects": ["Courier"]}}
                        elif cmd == "execute_code":
                            reply = {"status": "success", "result": {"executed": True}}
                        else:
                            reply = {"status": "error", "message": "boom"}
                        conn.sendall(json.dumps(reply).encode("utf8"))
                        # Keep socket open briefly to verify client breaks on complete JSON.
                        stop.wait(0.25)

            thread = Thread(target=serve_mock, daemon=True)
            thread.start()
            try:
                ok_resp = mcp_client.send_addon_command("127.0.0.1", port, "get_scene_info", {})
                self.assertEqual(ok_resp["result"]["objects"], ["Courier"])

                with self.assertRaisesRegex(RuntimeError, "boom"):
                    mcp_client.send_addon_command("127.0.0.1", port, "bad_command", {})

                info = mcp_client.inspect_mcp({"mcpHost": "127.0.0.1", "mcpPort": port, "mcpCommand": ""})
                self.assertTrue(info["connected"])
                self.assertEqual(info["sceneInfo"]["name"], "Scene")
                self.assertIn("get_scene_info", info["tools"])
                self.assertIn("execute_code", info["tools"])
                self.assertEqual(info["error"], "")

                with tempfile.TemporaryDirectory() as directory:
                    blend_path = Path(directory) / "nested" / "scene.blend"
                    blend_path.parent.mkdir(parents=True, exist_ok=True)
                    blend_path.write_bytes(b"BLENDER")
                    sync = mcp_client.push_scene_to_blender({"mcpHost": "127.0.0.1", "mcpPort": port}, blend_path)
                    self.assertTrue(sync["synced"])
                    self.assertEqual(sync["scene"], str(blend_path.resolve()))
                    code = requests_seen[-1]["params"]["code"]
                    match = re.search(r"open_mainfile\(filepath=(.*)\)", code)
                    self.assertIsNotNone(match)
                    self.assertEqual(json.loads(match.group(1)), str(blend_path.resolve()))
            finally:
                stop.set()
                thread.join(timeout=2)


class ServerHandlerTests(unittest.TestCase):
    """Exercise HTTP endpoints on a disposable port with isolated temp studio state."""

    def test_standalone_studio(self):
        """A checkout without a local add-on still serves the app and its status."""
        with patch.object(server, "extension", Extension()), isolated_server() as (address, _):
            self.assertEqual(http_request(address, "GET", "/")[0], 200)
            status, info = http_request(address, "GET", "/api/studio")
            self.assertEqual(status, 200)
            self.assertIsNone(info["extension"])
            self.assertEqual(http_request(address, "GET", "/unknown")[0], 404)

    def test_extension_hooks(self):
        """An add-on answers its own routes, shows its link and leaves the rest alone."""
        class Demo(Extension):
            link = {"label": "Demo", "href": "/demo"}

            def get(self, handler, path):
                if path != "/demo":
                    return False
                handler.send({"demo": True})
                return True

            def post(self, handler, path, value):
                if path != "/demo":
                    return False
                handler.send({"echo": value})
                return True

        with patch.object(server, "extension", Demo()), isolated_server() as (address, _):
            self.assertEqual(http_request(address, "GET", "/demo"), (200, {"demo": True}))
            self.assertEqual(http_request(address, "POST", "/demo", {"a": 1}), (200, {"echo": {"a": 1}}))
            self.assertEqual(http_request(address, "GET", "/api/studio")[1]["extension"], Demo.link)
            self.assertEqual(http_request(address, "GET", "/")[0], 200)

    def test_extension_discovery(self):
        """A checkout without an add-on gets the inert default."""
        with tempfile.TemporaryDirectory() as directory:
            self.assertIs(type(load_extension(Path(directory))), Extension)

    def test_health_endpoint(self):
        """Expose app identity, root path, pid and code fingerprint."""
        with isolated_server() as (address, _):
            status, body = http_request(address, "GET", "/api/health")
            self.assertEqual(status, 200)
            self.assertEqual(body, {
                "app": "simpFlow",
                "root": str(storage.ROOT),
                "pid": os.getpid(),
                "fingerprint": server.FINGERPRINT,
                "debug": True,
                "renderNeedsMcp": False,
            })

    def test_studio_endpoint_fields(self):
        """Return 12-key runtime defaults, mcpEnvOverride, installations, MCP status and sorted styles."""
        clean_env = os.environ.copy()
        clean_env.pop("BLENDER_MCP_HOST", None)
        clean_env.pop("BLENDER_MCP_PORT", None)
        with isolated_server() as (address, _), patch.dict(os.environ, clean_env, clear=True), patch.object(
            server, "blender_mcp", return_value={"connected": False, "host": "127.0.0.1", "port": 9876,
                                                 "command": "", "commandFound": False, "commandPath": None, "args": ""}
        ):
            status, body = http_request(address, "GET", "/api/studio")
            self.assertEqual(status, 200)
            for key in ("runtime", "installations", "mcp", "styles", "mcpEnvOverride"):
                self.assertIn(key, body)
            self.assertFalse(body["mcpEnvOverride"])
            self.assertEqual(len(body["runtime"]), 12)
            self.assertEqual(body["runtime"], runtime.RUNTIME_DEFAULTS)
            self.assertIsInstance(body["installations"], list)
            self.assertEqual(body["styles"][0]["id"], "courier")
            self.assertEqual(len(body["styles"]), 20)
            for item in body["styles"]:
                self.assertIn("category", item)

            with patch.dict(os.environ, {"BLENDER_MCP_PORT": "9999"}):
                override_status, override_body = http_request(address, "GET", "/api/studio")
                self.assertEqual(override_status, 200)
                self.assertTrue(override_body["mcpEnvOverride"])

    def test_post_runtime_persists_and_rejects_invalid(self):
        """Save valid runtime configuration to temp RUNTIME_SETTINGS and reject invalid payloads."""
        valid = dict(
            runtime.RUNTIME_DEFAULTS,
            projectName="Courier Lab",
            mcpPort=9944,
            defaultDetail="High",
            defaultStyle="pixar_sss",
            defaultEngine="eevee",
        )
        with isolated_server() as (address, paths), patch.object(
            server, "blender_mcp", return_value={"connected": False, "host": "127.0.0.1", "port": 9944,
                                                 "command": "", "commandFound": False, "commandPath": None, "args": ""}
        ), patch.object(server.Handler, "log_request"):
            status, body = http_request(address, "POST", "/api/runtime", valid)
            self.assertEqual(status, 200)
            self.assertEqual(body["runtime"], valid)
            self.assertEqual(json.loads(paths["runtime"].read_text(encoding="utf8")), valid)

            for bad in (
                dict(valid, mcpPort=0),
                dict(valid, unknownKey=1),
                dict(valid, defaultStyle="missing_style"),
                dict(valid, mcpHost="bad host"),
            ):
                with self.subTest(bad=bad):
                    err_status, err_body = http_request(address, "POST", "/api/runtime", bad)
                    self.assertEqual(err_status, 400)
                    self.assertIn("error", err_body)
                    self.assertEqual(json.loads(paths["runtime"].read_text(encoding="utf8")), valid)

    def test_post_runtime_scan_probes_without_persisting(self):
        """Return live probe results for a draft runtime config without mutating temp RUNTIME_SETTINGS."""
        saved = dict(runtime.RUNTIME_DEFAULTS, projectName="Saved Studio", mcpPort=9876)
        clean_env = os.environ.copy()
        clean_env.pop("BLENDER_MCP_HOST", None)
        clean_env.pop("BLENDER_MCP_PORT", None)
        with isolated_server() as (address, paths), patch.dict(os.environ, clean_env, clear=True), \
                patch.object(server.Handler, "log_request"):
            paths["runtime"].write_text(json.dumps(saved), encoding="utf8")
            fake_blender = paths["root"] / "fake_blender.exe"
            fake_cmd = paths["root"] / "fake_mcp.exe"
            fake_blender.write_text("", encoding="utf8")
            fake_cmd.write_text("", encoding="utf8")

            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                listener.bind(("127.0.0.1", 0))
                listener.listen(1)
                open_port = listener.getsockname()[1]
                draft = dict(
                    runtime.RUNTIME_DEFAULTS,
                    projectName="Draft Probe",
                    blenderPath=str(fake_blender),
                    mcpCommand=str(fake_cmd),
                    mcpHost="127.0.0.1",
                    mcpPort=open_port,
                )
                status, body = http_request(address, "POST", "/api/runtime/scan", draft)

            self.assertEqual(status, 200)
            self.assertEqual(body["runtime"], saved)
            self.assertIn("probe", body)
            self.assertEqual(body["probe"]["blender"], str(fake_blender))
            self.assertEqual(body["probe"]["blenderVersion"], "4.2.0")
            self.assertTrue(body["probe"]["mcp"]["connected"])
            self.assertEqual(body["probe"]["mcp"]["port"], open_port)
            self.assertTrue(body["probe"]["mcp"]["commandFound"])
            self.assertEqual(json.loads(paths["runtime"].read_text(encoding="utf8")), saved)

            err_status, err_body = http_request(address, "POST", "/api/runtime/scan", dict(saved, mcpPort=65536))
            self.assertEqual(err_status, 400)
            self.assertIn("error", err_body)
            self.assertEqual(json.loads(paths["runtime"].read_text(encoding="utf8")), saved)

    def test_post_pick_path(self):
        """Return picked executable path and reject malformed picker arguments."""
        with isolated_server() as (address, _), \
                patch.object(server, "pick_executable", return_value=r"C:\Blender\blender.exe") as picker, \
                patch.object(server.Handler, "log_request"):
            status, body = http_request(address, "POST", "/api/pick-path",
                                        {"title": "Choose Blender", "initial": r"C:\Blender", "kind": "blender"})
            self.assertEqual(status, 200)
            self.assertEqual(body, {"path": r"C:\Blender\blender.exe"})
            picker.assert_called_once_with(title="Choose Blender", initial=r"C:\Blender", kind="blender")

            picker.reset_mock()
            bad_status, bad_body = http_request(address, "POST", "/api/pick-path", {"title": "Bad\nTitle"})
            self.assertEqual(bad_status, 400)
            self.assertIn("error", bad_body)
            picker.assert_not_called()

    def test_preview_traversal_returns_404(self):
        """Reject path-traversal or malformed run identifiers on /preview.png."""
        with isolated_server() as (address, _), patch.object(server.Handler, "log_request"), \
                patch.object(server.Handler, "log_error"):
            for query in ("..%2F..", "../..", "not-a-run", "20260101-000000-abcdef"):
                with self.subTest(query=query):
                    status, _ = http_request(address, "GET", f"/preview.png?run={query}")
                    self.assertEqual(status, 404)

    def test_download_endpoint(self):
        """Serve render.png/webp/jpg as attachments and reject invalid run identifiers with 404."""
        png_bytes = make_png_bytes(size=(8, 8))
        with isolated_server() as (address, paths), patch.object(server.Handler, "log_request"), \
                patch.object(server.Handler, "log_error"):
            cases = (
                ("20261218-140001-aaaaaa", "render.png", png_bytes, "png", None),
                ("20261218-140002-bbbbbb", "render.webp", b"RIFFdemoWEBP", "webp", {"exportFile": "render.webp"}),
                ("20261218-140003-cccccc", "render.jpg", b"\xff\xd8\xffdemo", "jpg", {"exportFile": "render.jpg"}),
            )
            for run_id, filename, raw_bytes, ext, report in cases:
                with self.subTest(run_id=run_id):
                    run_dir = paths["output"] / "runs" / run_id
                    run_dir.mkdir(parents=True, exist_ok=True)
                    (run_dir / filename).write_bytes(raw_bytes)
                    if report is not None:
                        (run_dir / "report.json").write_text(json.dumps(report), encoding="utf8")
                    with closing(HTTPConnection(*address, timeout=4)) as client:
                        client.request("GET", f"/download?run={run_id}", headers={"Host": "localhost:8765"})
                        response = client.getresponse()
                        body = response.read()
                        self.assertEqual(response.status, 200)
                        self.assertEqual(body, raw_bytes)
                        self.assertEqual(
                            response.getheader("Content-Disposition"),
                            f'attachment; filename="simpflow-{run_id}.{ext}"',
                        )

            for bad_run in ("..%2F..", "bad-id", "20261218-149999-ffffff"):
                with self.subTest(bad_run=bad_run):
                    status, _ = http_request(address, "GET", f"/download?run={bad_run}")
                    self.assertEqual(status, 404)

    def test_render_extended_saves_only_core_settings(self):
        """Save only core preferences to SETTINGS while forwarding full extended options to worker."""
        received = []
        complete = Event()

        def capture(value):
            """Capture options delivered to the background render worker and mark job done."""
            received.append(value)
            with server.lock:
                server.job.update(status="done", message="ok")
            complete.set()

        core = {"theme": "monokai", "angle": 22, "equipped": True}
        extended = {
            **core,
            "palette": {k: v.upper() for k, v in PALETTE.items()},
            "detail": "Low",
            "style": "synthwave",
            "engine": "eevee",
            "socket": "neck",
            "pose": "cheer",
            "elevation": 18.5,
            "scale": 5.0,
            "resolution": 512,
            "samples": 8,
            "exposure": 0.5,
            "widthScale": 1.1,
            "heightScale": 0.95,
            "prompt": "Synthwave courier cheering",
            "projectName": "Neon Courier",
        }
        expected_worker = {**extended, "palette": PALETTE}

        with isolated_server() as (address, paths), patch.object(server, "worker", capture), \
                patch.object(server.Handler, "log_request"):
            err_status, err_body = http_request(address, "POST", "/api/render", {**core, "samples": 999})
            self.assertEqual(err_status, 400)
            self.assertIn("error", err_body)
            self.assertEqual(received, [])
            self.assertFalse(paths["settings"].exists())

            status, body = http_request(address, "POST", "/api/render", extended)
            self.assertEqual(status, 200)
            self.assertTrue(complete.wait(2))
            self.assertEqual(received, [expected_worker])
            self.assertEqual(body["settings"], core)
            self.assertEqual(json.loads(paths["settings"].read_text(encoding="utf8")), core)

    def test_upload_and_serve_image(self):
        """Upload a PNG via /api/upload, fetch it at /uploads/<assetId> and block traversal IDs."""
        png_bytes = make_png_bytes(mode="RGBA", size=(40, 40))
        with isolated_server() as (address, _), patch.object(server.Handler, "log_request"), \
                patch.object(server.Handler, "log_error"):
            status, body = http_request(address, "POST", "/api/upload",
                                        {"filename": "star.png", "dataUrl": make_data_url(png_bytes)})
            self.assertEqual(status, 200)
            asset_id = body["assetId"]
            self.assertEqual(body["url"], f"/uploads/{asset_id}")

            get_status, raw = http_request(address, "GET", f"/uploads/{asset_id}")
            self.assertEqual(get_status, 200)
            self.assertEqual(raw, png_bytes)

            for bad in ("..%2F..%2Fsecret.png", "not-an-id.png", "0123456789abcdef.png"):
                with self.subTest(bad=bad):
                    err_status, _ = http_request(address, "GET", f"/uploads/{bad}")
                    self.assertEqual(err_status, 404)

    def test_upload_mesh_endpoint(self):
        """Accept valid .obj mesh uploads via dataBase64 or dataUrl and reject disallowed extensions."""
        obj_b64 = base64.b64encode(b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n").decode("ascii")
        obj_url = f"data:text/plain;base64,{obj_b64}"
        with isolated_server() as (address, _), patch.object(server.Handler, "log_request"):
            status, body = http_request(address, "POST", "/api/upload-mesh",
                                        {"filename": "hero.obj", "dataBase64": obj_b64})
            self.assertEqual(status, 200)
            self.assertRegex(body["assetId"], r"^[0-9a-f]{16}\.obj$")
            self.assertEqual(body["filename"], "hero.obj")

            url_status, url_body = http_request(address, "POST", "/api/upload-mesh",
                                                {"filename": "hero_url.obj", "dataUrl": obj_url})
            self.assertEqual(url_status, 200)
            self.assertRegex(url_body["assetId"], r"^[0-9a-f]{16}\.obj$")
            self.assertEqual(url_body["filename"], "hero_url.obj")

            err_status, err_body = http_request(address, "POST", "/api/upload-mesh",
                                                {"filename": "malware.exe", "dataBase64": obj_b64})
            self.assertEqual(err_status, 400)
            self.assertIn("error", err_body)

    def test_styles_compile_and_save_endpoints(self):
        """Compile natural-language styles and save presets inside a temp styles dir."""
        with isolated_server() as (address, paths), patch.object(server.Handler, "log_request"):
            styles_dir = paths["root"] / "config" / "styles"
            styles_dir.mkdir(parents=True, exist_ok=True)
            with patch.object(server, "ROOT", paths["root"]), patch.object(runtime, "ROOT", paths["root"]):
                bad_status, bad_body = http_request(address, "POST", "/api/styles/compile", {"description": "  "})
                self.assertEqual(bad_status, 400)
                self.assertIn("error", bad_body)

                comp_status, comp_body = http_request(
                    address, "POST", "/api/styles/compile",
                    {"description": "moody claymation no outline", "name": "Temp Clay"},
                )
                self.assertEqual(comp_status, 200)
                compiled = comp_body["style"]
                style_compiler.validate_style_recipe(compiled)
                self.assertEqual(compiled["name"], "Temp Clay")
                self.assertEqual(compiled["shading"]["outline"], 0.0)

                save_status, save_body = http_request(
                    address, "POST", "/api/styles/save",
                    {"style": compiled, "name": "Temp Clay"},
                )
                self.assertEqual(save_status, 200)
                self.assertEqual(save_body["saved"]["id"], "custom_temp_clay")
                self.assertTrue((styles_dir / "custom_temp_clay.json").is_file())
                self.assertIn("custom_temp_clay", {s["id"] for s in save_body["styles"]})

    def test_mcp_tools_and_sync_endpoints(self):
        """Forward MCP inspection and sync requests cleanly with mocked mcp_client calls."""
        with isolated_server() as (address, paths), patch.object(server.Handler, "log_request"):
            with patch.object(mcp_client, "inspect_mcp",
                              return_value={"connected": True, "host": "127.0.0.1", "port": 9876,
                                            "sceneInfo": {"objects": ["Courier"]},
                                            "tools": ["get_scene_info", "execute_code"], "error": ""}) as mock_inspect:
                tools_status, tools_body = http_request(address, "POST", "/api/mcp/tools", {})
                self.assertEqual(tools_status, 200)
                self.assertTrue(tools_body["connected"])
                mock_inspect.assert_called_once()

            no_latest_status, no_latest_body = http_request(address, "POST", "/api/mcp/sync", {})
            self.assertEqual(no_latest_status, 400)
            self.assertIn("error", no_latest_body)

            run_dir = paths["output"] / "runs" / "20261218-120000-abcdef"
            run_dir.mkdir(parents=True, exist_ok=True)
            render_png = run_dir / "render.png"
            render_png.write_bytes(make_png_bytes(size=(8, 8)))
            with patch.object(server, "latest", return_value=render_png):
                no_blend_status, _ = http_request(address, "POST", "/api/mcp/sync", {})
                self.assertEqual(no_blend_status, 400)

                scene_blend = run_dir / "scene.blend"
                scene_blend.write_bytes(b"BLENDER")
                saved_rt = dict(runtime.RUNTIME_DEFAULTS, projectName="Saved Bot", mcpPort=9911)
                paths["runtime"].write_text(json.dumps(saved_rt), encoding="utf8")
                with patch.object(mcp_client, "push_scene_to_blender",
                                  return_value={"ok": True, "message": "Synced"}) as mock_push:
                    sync_status, sync_body = http_request(address, "POST", "/api/mcp/sync", {})
                    self.assertEqual(sync_status, 200)
                    self.assertTrue(sync_body["ok"])
                    self.assertEqual(sync_body["message"], "Synced")
                    mock_push.assert_called_once_with(saved_rt, scene_blend)

                    mock_push.reset_mock()
                    partial_status, partial_body = http_request(
                        address, "POST", "/api/mcp/sync", {"projectName": "Courier"}
                    )
                    self.assertEqual(partial_status, 200)
                    self.assertTrue(partial_body["ok"])
                    mock_push.assert_called_once_with(dict(saved_rt, projectName="Courier"), scene_blend)

                    mock_push.reset_mock()
                    bad_status, bad_body = http_request(address, "POST", "/api/mcp/sync", {"bogus": 1})
                    self.assertEqual(bad_status, 400)
                    self.assertIn("error", bad_body)
                    mock_push.assert_not_called()

    def test_blender_launch_endpoint(self):
        """Invoke launch_blender with withMcp and map RuntimeError to HTTP 400."""
        with isolated_server() as (address, _), patch.object(server.Handler, "log_request"):
            with patch.object(server, "launch_blender",
                              return_value={"launched": True, "blender": "blender", "version": "3.0.0"}) as launcher:
                status, body = http_request(address, "POST", "/api/blender/launch", {"withMcp": True})
                self.assertEqual(status, 200)
                self.assertTrue(body["launched"])
                launcher.assert_called_once_with(with_mcp=True)

            with patch.object(server, "launch_blender", side_effect=RuntimeError("Blender missing")):
                err_status, err_body = http_request(address, "POST", "/api/blender/launch", {})
                self.assertEqual(err_status, 400)
                self.assertIn("error", err_body)

    def test_selective_409_while_rendering(self):
        """Allow non-conflicting routes during renders while returning 409 for render/runtime/style saves."""
        saved_runtime = dict(runtime.RUNTIME_DEFAULTS, projectName="Before Render")
        new_runtime = dict(runtime.RUNTIME_DEFAULTS, projectName="Blocked Update")
        with isolated_server() as (address, paths), \
                patch.object(server, "job", {"status": "running", "message": "Rendering in Blender…"}), \
                patch.object(server, "blender_mcp",
                             return_value={"connected": False, "host": "127.0.0.1", "port": 9876,
                                           "command": "", "commandFound": False, "commandPath": None, "args": ""}), \
                patch.object(server.Handler, "log_request"):
            paths["runtime"].write_text(json.dumps(saved_runtime), encoding="utf8")

            s_status, s_body = http_request(address, "POST", "/api/settings",
                                            {"theme": "monokai", "angle": 12, "equipped": False})
            self.assertEqual(s_status, 200)
            self.assertEqual(s_body["settings"]["angle"], 12)

            scan_status, scan_body = http_request(address, "POST", "/api/runtime/scan", {})
            self.assertEqual(scan_status, 200)
            self.assertEqual(scan_body["runtime"], saved_runtime)

            comp_status, comp_body = http_request(address, "POST", "/api/styles/compile",
                                                  {"description": "warm pastel toy"})
            self.assertEqual(comp_status, 200)
            self.assertIn("style", comp_body)

            for route, payload in (
                ("/api/render", {"theme": "monokai", "angle": 0, "equipped": True}),
                ("/api/runtime", new_runtime),
                ("/api/styles/save", {"style": comp_body["style"], "name": "Blocked Style"}),
            ):
                with self.subTest(route=route):
                    c_status, c_body = http_request(address, "POST", route, payload)
                    self.assertEqual(c_status, 409)
                    self.assertIn("error", c_body)

            self.assertEqual(json.loads(paths["runtime"].read_text(encoding="utf8")), saved_runtime)



MCP_DOWN = {"connected": False, "host": "127.0.0.1", "port": 9876,
            "command": "", "commandFound": False, "commandPath": None, "args": ""}
MCP_UP = dict(MCP_DOWN, connected=True)


class DebugGateTests(unittest.TestCase):
    """Hidden debug flag resolution, the MCP render gate, settings protection and live hand-off."""

    def test_debug_precedence_env_over_file_over_default(self):
        """SIMPFLOW_DEBUG wins over settings.json `debug`, which wins over the False default."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            with patch.object(runtime, "SETTINGS", path):
                with patch.dict(os.environ, {}, clear=False):
                    os.environ.pop(runtime.DEBUG_ENV, None)
                    self.assertFalse(runtime.debug_enabled())  # fresh install: no file, no env
                    path.write_text(json.dumps({"theme": "night", "debug": True}), encoding="utf8")
                    self.assertTrue(runtime.debug_enabled())  # file on
                    path.write_text(json.dumps({"debug": "yes"}), encoding="utf8")
                    self.assertFalse(runtime.debug_enabled())  # only a real boolean counts in the file
                    path.write_text(json.dumps({"debug": True}), encoding="utf8")
                    for raw, expected in (("0", False), ("false", False), ("NO", False),
                                          ("1", True), ("true", True), (" Yes ", True)):
                        with self.subTest(env=raw):
                            os.environ[runtime.DEBUG_ENV] = raw
                            self.assertIs(runtime.debug_enabled(), expected)
                    path.write_text(json.dumps({"debug": False}), encoding="utf8")
                    os.environ[runtime.DEBUG_ENV] = "1"
                    self.assertTrue(runtime.debug_enabled())  # env on beats file off
                    os.environ[runtime.DEBUG_ENV] = "maybe"
                    self.assertFalse(runtime.debug_enabled())  # unknown env value falls back to file

    def test_render_requires_mcp_when_debug_off(self):
        """Normal mode returns 409 mcp_required and launches nothing when the add-on is down."""
        dispatched = []
        with isolated_server() as (address, paths), \
                patch.dict(os.environ, {runtime.DEBUG_ENV: "0"}), \
                patch.object(runtime, "blender_mcp", return_value=dict(MCP_DOWN)), \
                patch.object(server, "worker", lambda options: dispatched.append(options)), \
                patch.object(runtime, "subprocess") as fake_subprocess, \
                patch.object(server.Handler, "log_request"):
            health_status, health = http_request(address, "GET", "/api/health")
            self.assertEqual(health_status, 200)
            self.assertFalse(health["debug"])
            self.assertTrue(health["renderNeedsMcp"])
            _, studio = http_request(address, "GET", "/api/studio")
            self.assertFalse(studio["debug"])
            self.assertTrue(studio["renderNeedsMcp"])

            status, body = http_request(address, "POST", "/api/render",
                                        {"theme": "night", "angle": 0, "equipped": True})
            self.assertEqual(status, 409)
            self.assertEqual(body, {"error": "Open Blender with the simpFlow MCP add-on to render.",
                                    "code": "mcp_required"})
            self.assertEqual(dispatched, [])
            fake_subprocess.run.assert_not_called()
            fake_subprocess.Popen.assert_not_called()
            self.assertFalse(paths["settings"].exists())
            self.assertNotEqual(server.job.get("status"), "running")

    def test_render_allowed_with_mcp_or_debug(self):
        """Normal mode with MCP up, or debug mode with MCP down, both dispatch the render."""
        for env, probe in (("0", MCP_UP), ("1", MCP_DOWN)):
            with self.subTest(debug=env, connected=probe["connected"]):
                dispatched = []
                with isolated_server() as (address, _), \
                        patch.dict(os.environ, {runtime.DEBUG_ENV: env}), \
                        patch.object(runtime, "blender_mcp", return_value=dict(probe)), \
                        patch.object(server, "worker", lambda options, dispatched=dispatched: dispatched.append(options)), \
                        patch.object(server.Handler, "log_request"):
                    status, _ = http_request(address, "POST", "/api/render",
                                             {"theme": "night", "angle": 0, "equipped": True})
                    self.assertEqual(status, 200)
                    self.assertEqual(len(dispatched), 1)

    def test_settings_post_cannot_set_or_drop_debug(self):
        """The browser can neither toggle `debug` nor erase it when preferences are rewritten."""
        with isolated_server() as (address, paths), patch.object(server.Handler, "log_request"), \
                patch.object(server, "blender_mcp", return_value=dict(MCP_DOWN)), \
                patch.object(runtime, "blender_mcp", return_value=dict(MCP_DOWN)), \
                patch.object(server, "worker", lambda options: None):
            paths["settings"].write_text(json.dumps({"theme": "night", "angle": 0, "equipped": True,
                                                     "debug": True}), encoding="utf8")
            prefs = {"theme": "monokai", "angle": 30, "equipped": False}

            bad_status, bad_body = http_request(address, "POST", "/api/settings", dict(prefs, debug=False))
            self.assertEqual(bad_status, 400)
            self.assertIn("error", bad_body)
            self.assertTrue(json.loads(paths["settings"].read_text(encoding="utf8"))["debug"])

            ok_status, ok_body = http_request(address, "POST", "/api/settings", prefs)
            self.assertEqual(ok_status, 200)
            self.assertEqual(ok_body["settings"], prefs)  # hidden key never reaches the browser
            self.assertEqual(json.loads(paths["settings"].read_text(encoding="utf8")), dict(prefs, debug=True))

            render_status, _ = http_request(address, "POST", "/api/render",
                                            {"theme": "night", "angle": 5, "equipped": True})
            self.assertEqual(render_status, 200)
            self.assertEqual(json.loads(paths["settings"].read_text(encoding="utf8")),
                             {"theme": "night", "angle": 5, "equipped": True, "debug": True})

            with self.assertRaises(ValueError):
                runtime.validate(dict(prefs, debug=True))

    def test_live_sync_failure_does_not_fail_render(self):
        """A push error is recorded as liveSync while the job still finishes as done."""
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "report.json").write_text(json.dumps({"triangles": 1200, "detail": "Low"}), encoding="utf8")
            (folder / "scene.blend").write_bytes(b"BLENDER")
            with patch.object(server, "render", return_value=folder), \
                    patch.object(server, "job", {"status": "running"}), \
                    patch.object(runtime, "blender_mcp", return_value=dict(MCP_UP)), \
                    patch.object(mcp_client, "push_scene_to_blender",
                                 side_effect=RuntimeError("Blender addon socket closed")) as push:
                server.worker({"theme": "night", "angle": 0, "equipped": True})
                self.assertEqual(server.job["status"], "done")
                self.assertEqual(server.job["liveSync"],
                                 {"synced": False, "error": "Blender addon socket closed"})
                push.assert_called_once()
                self.assertEqual(push.call_args.args[1], folder / "scene.blend")

            with patch.object(server, "render", return_value=folder), \
                    patch.object(server, "job", {"status": "running"}), \
                    patch.object(runtime, "blender_mcp", return_value=dict(MCP_UP)), \
                    patch.object(mcp_client, "push_scene_to_blender", return_value={"synced": True}):
                server.worker({"theme": "night", "angle": 0, "equipped": True})
                self.assertEqual(server.job["liveSync"], {"synced": True, "error": None})

            with patch.object(server, "render", return_value=folder), \
                    patch.object(server, "job", {"status": "running"}), \
                    patch.object(runtime, "blender_mcp", return_value=dict(MCP_DOWN)), \
                    patch.object(mcp_client, "push_scene_to_blender") as push:
                server.worker({"theme": "night", "angle": 0, "equipped": True})
                self.assertEqual(server.job["status"], "done")
                self.assertEqual(server.job["liveSync"], {"synced": False, "error": None})
                push.assert_not_called()
