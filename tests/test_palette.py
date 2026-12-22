"""Exercise render palettes over HTTP without launching Blender or using live preferences."""
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import patch

from lib import runtime
from src import server

# Palette tests render without a live Blender, which only debug mode allows.
os.environ["SIMPFLOW_DEBUG"] = "1"


OPTIONS = dict(theme="monokai", angle=-42, equipped=False)
PALETTE = dict(ink="#123456", cream="#ffedcb", orange="#f07423",
               accent="#00abcd", leather="#875432")


@contextmanager
def render_server():
    """Run the real handler on a disposable port with isolated settings and a mock worker."""
    with tempfile.TemporaryDirectory() as directory, ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as http:
        path = Path(directory) / "settings.json"
        with (patch.object(server, "SETTINGS", path), patch.object(runtime, "SETTINGS", path),
              patch.object(server, "job", {}), patch.object(server, "latest", return_value=None),
              patch.object(server, "blender", return_value="blender"),
              patch.object(server, "blender_version", return_value="3.0.0"),
              patch.object(server, "worker") as worker):
            thread = Thread(target=http.serve_forever, args=(0.05,))
            thread.start()
            try:
                yield http.server_address, path, worker
            finally:
                http.shutdown()
                thread.join()


def post_render(address, options):
    """Send JSON to the test port with a host accepted by the local API."""
    with closing(HTTPConnection(*address, timeout=4)) as client:
        headers = {"Content-Type": "application/json", "Host": "localhost:8765"}
        client.request("POST", "/api/render", json.dumps(options), headers)
        response = client.getresponse()
        return response.status, json.load(response)


class PaletteTests(unittest.TestCase):
    """Keep per-render colors separate from saved studio preferences."""

    def test_render_palette(self):
        """Deliver normalized colors to the worker and save only the three preferences."""
        with render_server() as (address, path, worker):
            received = Event()
            worker.side_effect = lambda options: received.set()
            status, body = post_render(address, dict(OPTIONS, palette=dict(PALETTE, accent="#00ABcd")))
            self.assertEqual(status, 200)
            self.assertTrue(received.wait(2))
            worker.assert_called_once_with(dict(OPTIONS, palette=PALETTE))
            self.assertEqual(body["settings"], OPTIONS)
            self.assertEqual(json.loads(path.read_text(encoding="utf8")), OPTIONS)

    def test_invalid_palettes(self):
        """Reject malformed palettes before scheduling a render or replacing saved settings."""
        missing = PALETTE.copy()
        del missing["leather"]
        invalid = [None, [], {}, missing, dict(missing, extra="#abcdef"), dict(PALETTE, extra="#abcdef")]
        invalid.extend(dict(PALETTE, ink=color) for color in
                       (123456, "123456", "#abc", "#12345678", "#12345g", "#123456\n"))
        with (render_server() as (address, path, worker), patch.object(server, "Thread") as dispatch,
              patch.object(server.Handler, "log_request")):
            saved = json.dumps(dict(OPTIONS, angle=17))
            path.write_text(saved, encoding="utf8")
            for palette in invalid:
                with self.subTest(palette=palette):
                    status, body = post_render(address, dict(OPTIONS, palette=palette))
                    self.assertEqual(status, 400)
                    self.assertIn("error", body)
                    dispatch.assert_not_called()
                    worker.assert_not_called()
                    self.assertEqual(path.read_text(encoding="utf8"), saved)
