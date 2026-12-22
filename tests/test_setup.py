"""Unit, HTTP API, CLI and headless Blender tests for setup and the bundled MCP add-on."""
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import subprocess
import sys
import tempfile
from threading import Thread
import unittest
from unittest.mock import MagicMock, patch

from lib import storage
from lib import runtime, setup
from src import server


def _contains_key(node, target):
    """Recursively check whether any nested dict contains `target`."""
    if isinstance(node, dict):
        if target in node:
            return True
        return any(_contains_key(val, target) for val in node.values())
    if isinstance(node, list):
        return any(_contains_key(item, target) for item in node)
    return False


def _stub_preflight(dismissed=False):
    """Return a minimal deterministic preflight dict with no hidden debug key."""
    return {
        "python": {"ok": True, "version": "3.10.0", "executable": sys.executable},
        "packages": {"ok": True, "items": [], "missing": []},
        "blender": {"ok": True, "path": "blender", "version": "3.0.0", "installations": [],
                    "downloadUrl": runtime.DOWNLOAD, "packageManager": {"available": False, "id": "", "label": "", "command": []}},
        "mcpAddon": {"installed": False, "module": "", "addonPath": "", "addonsDir": "",
                     "bundledAvailable": True, "connected": False, "host": "127.0.0.1", "port": 9876,
                     "commandFound": False, "command": "", "uvxAvailable": False},
        "gpu": {"hasGpu": False, "name": "", "vram": "", "ollamaAvailable": False, "ollamaPath": ""},
        "summary": {"ready": False, "coreReady": False, "dismissed": dismissed,
                    "showSplash": not dismissed, "missingSteps": ["mcp_addon"], "readyCount": 2, "totalCount": 4},
    }


@contextmanager
def isolated_setup_server():
    """Run server.Handler on a disposable port with isolated temp setup/runtime/settings files."""
    with tempfile.TemporaryDirectory() as directory, ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as http:
        state_dir = Path(directory)
        setup_path = state_dir / "setup.json"
        settings_path = state_dir / "settings.json"
        runtime_path = state_dir / "runtime.json"
        with (patch.object(runtime, "STATE", state_dir),
              patch.object(server, "STATE", state_dir),
              patch.object(setup, "SETUP_STATE", setup_path),
              patch.object(runtime, "SETTINGS", settings_path),
              patch.object(server, "SETTINGS", settings_path),
              patch.object(runtime, "RUNTIME_SETTINGS", runtime_path),
              patch.object(server, "RUNTIME_SETTINGS", runtime_path),
              patch.object(server.Handler, "log_request")):
            thread = Thread(target=http.serve_forever, args=(0.05,))
            thread.start()
            try:
                yield http.server_address, {"setup": setup_path, "settings": settings_path, "runtime": runtime_path}
            finally:
                http.shutdown()
                thread.join()


def _http_call(address, method, path, payload=None, origin=None):
    """Send a loopback HTTP request and return (status, parsed_json)."""
    with closing(HTTPConnection(*address, timeout=4)) as client:
        headers = {"Host": "localhost:8765"}
        if origin is not None:
            headers["Origin"] = origin
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload)
        client.request(method, path, body, headers)
        response = client.getresponse()
        return response.status, json.loads(response.read())


class SetupLibTests(unittest.TestCase):
    """Verify cross-platform add-on paths, preflight privacy and installer helpers."""

    def test_blender_addons_dir_platforms_and_invalid_version(self):
        """Resolve <X.Y>/scripts/addons per OS and return None for unparseable versions."""
        with patch.object(setup.os, "name", "nt"), \
                patch.object(setup, "Path", PureWindowsPath), \
                patch.dict(os.environ, {"APPDATA": r"C:\MockRoaming"}):
            win_dir = setup.blender_addons_dir(version="3.0.1")
            self.assertEqual(win_dir.parts[-5:], ("Blender Foundation", "Blender", "3.0", "scripts", "addons"))

        class _FakePosixPath(PurePosixPath):
            """PurePosixPath subclass providing home() for cross-platform path assertions."""

            @classmethod
            def home(cls):
                """Return a deterministic mock home directory."""
                return cls("/tmp/mockhome")

        with patch.object(setup.os, "name", "posix"), patch.object(setup.sys, "platform", "darwin"), \
                patch.object(setup, "Path", _FakePosixPath):
            mac_dir = setup.blender_addons_dir(version="4.2.0")
            self.assertEqual(mac_dir.parts[-6:], ("Library", "Application Support", "Blender", "4.2", "scripts", "addons"))

        with patch.object(setup.os, "name", "posix"), patch.object(setup.sys, "platform", "linux"), \
                patch.object(setup, "Path", _FakePosixPath), \
                patch.dict(os.environ, {"XDG_CONFIG_HOME": "/tmp/mockxdg"}):
            linux_xdg = setup.blender_addons_dir(version="3.6.5")
            self.assertEqual(linux_xdg.parts[-4:], ("blender", "3.6", "scripts", "addons"))

        clean_env = os.environ.copy()
        clean_env.pop("XDG_CONFIG_HOME", None)
        with patch.object(setup.os, "name", "posix"), patch.object(setup.sys, "platform", "linux"), \
                patch.object(setup, "Path", _FakePosixPath), \
                patch.dict(os.environ, clean_env, clear=True):
            linux_default = setup.blender_addons_dir(version="3.6.5")
            self.assertEqual(linux_default.parts[-5:], (".config", "blender", "3.6", "scripts", "addons"))

        self.assertIsNone(setup.blender_addons_dir(version="dev-build"))
        with patch.object(setup, "blender", return_value="blender"), \
                patch.object(setup, "blender_version", return_value=None):
            self.assertIsNone(setup.blender_addons_dir())

    def test_detect_mcp_addon_candidates_and_empty(self):
        """Recognize all four add-on layouts, prefer simpflow_mcp_addon, and report empty dirs."""
        with tempfile.TemporaryDirectory() as directory:
            addons_dir = Path(directory)
            with patch.object(setup, "blender_addons_dir", return_value=None):
                self.assertEqual(setup.detect_mcp_addon(),
                                 {"installed": False, "module": "", "addonPath": "", "addonsDir": ""})

            with patch.object(setup, "blender_addons_dir", return_value=addons_dir):
                self.assertEqual(setup.detect_mcp_addon(),
                                 {"installed": False, "module": "", "addonPath": "", "addonsDir": str(addons_dir)})

                for rel_path, expected_mod in (
                    ("addon.py", "addon"),
                    ("blender_mcp/__init__.py", "blender_mcp"),
                    ("blender_mcp.py", "blender_mcp"),
                    ("simpflow_mcp_addon.py", "simpflow_mcp_addon"),
                ):
                    with self.subTest(rel_path=rel_path):
                        target = addons_dir / rel_path
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text("# stub\n", encoding="utf8")
                        result = setup.detect_mcp_addon()
                        self.assertTrue(result["installed"])
                        self.assertEqual(result["module"], expected_mod)
                        self.assertEqual(Path(result["addonPath"]), target)
                        # Remove each file except when testing preference at the end.
                        if rel_path != "addon.py":
                            target.unlink()

                preferred = addons_dir / "simpflow_mcp_addon.py"
                preferred.write_text("# preferred\n", encoding="utf8")
                self.assertEqual(setup.detect_mcp_addon()["module"], "simpflow_mcp_addon")

    def test_set_setup_dismissed_isolates_state(self):
        """Persist splash dismissal strictly in SETUP_STATE without touching runtime/settings."""
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            setup_path = state_dir / "setup.json"
            runtime_path = state_dir / "runtime.json"
            settings_path = state_dir / "settings.json"
            rt_raw = json.dumps({"projectName": "Untouched"})
            st_raw = json.dumps({"theme": "night", "angle": 17, "equipped": True, "debug": True})
            runtime_path.write_text(rt_raw, encoding="utf8")
            settings_path.write_text(st_raw, encoding="utf8")

            with (patch.object(setup, "SETUP_STATE", setup_path),
                  patch.object(runtime, "RUNTIME_SETTINGS", runtime_path),
                  patch.object(runtime, "SETTINGS", settings_path),
                  patch.object(setup, "blender", return_value="blender"),
                  patch.object(setup, "blender_version", return_value="3.0.0"),
                  patch.object(setup, "blender_installations", return_value=[]),
                  patch.object(setup, "detect_mcp_addon", return_value={"installed": False, "module": "", "addonPath": "", "addonsDir": ""}),
                  patch.object(setup, "blender_mcp", return_value={"connected": False, "host": "127.0.0.1", "port": 9876, "commandFound": False, "command": ""}),
                  patch.object(setup, "detect_gpu", return_value={"hasGpu": False, "name": "", "vram": "", "ollamaAvailable": False, "ollamaPath": ""})):
                after_hide = setup.set_setup_dismissed(True)
                saved = json.loads(setup_path.read_text(encoding="utf8"))
                self.assertTrue(saved["dismissed"])
                self.assertIsInstance(saved["updatedAt"], (int, float))
                self.assertTrue(after_hide["summary"]["dismissed"])
                self.assertFalse(after_hide["summary"]["showSplash"])

                after_show = setup.set_setup_dismissed(False)
                self.assertFalse(after_show["summary"]["dismissed"])
                self.assertTrue(after_show["summary"]["showSplash"])
                self.assertEqual(runtime_path.read_text(encoding="utf8"), rt_raw)
                self.assertEqual(settings_path.read_text(encoding="utf8"), st_raw)

    def test_show_splash_always_once_even_when_core_ready(self):
        """Show splash once on first visit even when all core tools are installed."""
        with tempfile.TemporaryDirectory() as directory:
            setup_path = Path(directory) / "setup.json"
            with (patch.object(setup, "SETUP_STATE", setup_path),
                  patch.object(setup, "_check_packages", return_value={"ok": True, "items": [], "missing": []}),
                  patch.object(setup, "blender", return_value="blender"),
                  patch.object(setup, "blender_version", return_value="3.0.0"),
                  patch.object(setup, "blender_installations", return_value=[{"path": "blender", "version": "3.0.0"}]),
                  patch.object(setup, "detect_mcp_addon", return_value={"installed": True, "module": "simpflow_mcp_addon", "addonPath": "a.py", "addonsDir": directory}),
                  patch.object(setup, "blender_mcp", return_value={"connected": False, "host": "127.0.0.1", "port": 9876, "commandFound": False, "command": ""}),
                  patch.object(setup, "detect_gpu", return_value={"hasGpu": False, "name": "", "vram": "", "ollamaAvailable": False, "ollamaPath": ""})):
                first = setup.preflight()
                self.assertTrue(first["summary"]["coreReady"])
                self.assertTrue(first["summary"]["showSplash"])
                dismissed = setup.set_setup_dismissed(True)
                self.assertFalse(dismissed["summary"]["showSplash"])
                re_enabled = setup.set_setup_dismissed(False)
                self.assertTrue(re_enabled["summary"]["showSplash"])

    def test_preflight_structure_and_no_debug_key(self):
        """Return the expected schema without exposing any debug key anywhere."""
        with tempfile.TemporaryDirectory() as directory:
            setup_path = Path(directory) / "setup.json"
            with (patch.object(setup, "SETUP_STATE", setup_path),
                  patch.object(setup, "blender", return_value="blender"),
                  patch.object(setup, "blender_version", return_value="3.0.0"),
                  patch.object(setup, "blender_installations", return_value=[{"path": "blender", "version": "3.0.0"}]),
                  patch.object(setup, "detect_mcp_addon", return_value={"installed": False, "module": "", "addonPath": "", "addonsDir": ""}),
                  patch.object(setup, "blender_mcp", return_value={"connected": False, "host": "127.0.0.1", "port": 9876, "commandFound": False, "command": ""}),
                  patch.object(setup, "detect_gpu", return_value={"hasGpu": False, "name": "", "vram": "", "ollamaAvailable": False, "ollamaPath": ""})):
                report = setup.preflight()

            self.assertEqual(set(report), {"python", "packages", "blender", "mcpAddon", "gpu", "summary"})
            self.assertFalse(_contains_key(report, "debug"))
            self.assertEqual(
                set(report["summary"]),
                {"ready", "coreReady", "dismissed", "showSplash", "missingSteps", "readyCount", "totalCount"},
            )

    def test_install_python_packages_missing_only_and_skip(self):
        """Skip pip when complete, install only missing allowlisted packages, reject others."""
        with patch.object(setup, "preflight", return_value=_stub_preflight()), \
                patch.object(setup.subprocess, "run") as mock_run:
            with patch.object(setup, "_check_packages", return_value={"ok": True, "items": [], "missing": []}):
                skipped = setup.install_python_packages()
            self.assertTrue(skipped["ok"])
            self.assertEqual(skipped["installed"], [])
            mock_run.assert_not_called()

            mock_run.return_value = MagicMock(returncode=0, stdout="Successfully installed pillow", stderr="")
            with patch.object(setup, "_check_packages", return_value={"ok": False, "items": [], "missing": ["pillow"]}):
                installed = setup.install_python_packages()
            self.assertTrue(installed["ok"])
            self.assertEqual(installed["installed"], ["pillow"])
            called_cmd = mock_run.call_args[0][0]
            self.assertEqual(called_cmd, [sys.executable, "-m", "pip", "install", "pillow"])

            mock_run.reset_mock()
            with patch.object(setup, "_check_packages", return_value={"ok": False, "items": [], "missing": ["evilpkg"]}):
                with self.assertRaises(ValueError):
                    setup.install_python_packages()
            mock_run.assert_not_called()

    def test_install_mcp_addon_atomic_copy_and_headless_enable(self):
        """Atomically copy simpflow_mcp_addon.py and invoke Blender headless to enable it."""
        with tempfile.TemporaryDirectory() as directory:
            addons_dir = Path(directory) / "addons"
            with (patch.object(setup, "blender_addons_dir", return_value=addons_dir),
                  patch.object(setup, "preflight", return_value=_stub_preflight()),
                  patch.object(setup.subprocess, "run",
                               return_value=MagicMock(returncode=0, stdout="Enabled", stderr="")) as mock_run):
                result = setup.install_mcp_addon(blender_binary=r"C:\Fake\blender.exe")

            target = addons_dir / "simpflow_mcp_addon.py"
            self.assertTrue(result["ok"])
            self.assertEqual(result["module"], "simpflow_mcp_addon")
            self.assertEqual(Path(result["addonPath"]), target)
            self.assertEqual(target.read_bytes(), setup.ADDON_SOURCE.read_bytes())
            self.assertEqual(list(addons_dir.glob("*.tmp")), [])
            cmd = mock_run.call_args[0][0]
            self.assertEqual(cmd[:4], [r"C:\Fake\blender.exe", "--background", "--python-exit-code", "1"])
            self.assertEqual(cmd[4], "--python-expr")
            self.assertIn("simpflow_mcp_addon", cmd[5])
            self.assertIn(f"addon_install(filepath={json.dumps(str(setup.ADDON_SOURCE))}", cmd[5])
            self.assertNotIn(json.dumps(str(target)), cmd[5])
            self.assertIn("save_userpref()", cmd[5])

    def test_launch_blender_installer_download(self):
        """Open the official download URL cleanly when method='download'."""
        with patch.object(setup.webbrowser, "open", return_value=True) as mock_open, \
                patch.object(setup, "preflight", return_value=_stub_preflight()):
            result = setup.launch_blender_installer(method="download")
        self.assertTrue(result["ok"])
        self.assertTrue(result["launched"])
        self.assertEqual(result["method"], "download")
        self.assertEqual(result["downloadUrl"], setup.DOWNLOAD)
        mock_open.assert_called_once_with(setup.DOWNLOAD)

    def test_summarize_install_error_strips_noise_and_fallback(self):
        """Filter noisy Blender startup banners while preserving real errors or fallback text."""
        noisy_stdout = "\n".join([
            "TBBmalloc: skip allocation functions replacement in ucrtbase.dll",
            "Blender 3.0.0 (hash f1cca3055776 built 2021-12-03)",
            "Read prefs: C:\\Users\\test\\userpref.blend",
            "Blender quit",
        ])
        noisy_stderr = "AL lib: (EE) UpdateDeviceParams: Failed to set 48000hz\nPermissionError: denied writing userpref"
        cleaned = setup._summarize_install_error(noisy_stdout, noisy_stderr, returncode=1)
        self.assertEqual(cleaned, "PermissionError: denied writing userpref")

        fallback = setup._summarize_install_error(noisy_stdout, "AL lib: warning", returncode=2)
        self.assertEqual(fallback, "Blender exited with code 2 without reporting a specific error.")

    def test_install_mcp_addon_nonzero_exit_reports_error_and_hint(self):
        """Return ok=False with summarized error and actionable hint when Blender fails."""
        with tempfile.TemporaryDirectory() as directory:
            addons_dir = Path(directory) / "addons"
            fake_proc = MagicMock(
                returncode=1,
                stdout="Blender 3.0.0\nRead prefs: userpref.blend\nBlender quit",
                stderr="RuntimeError: could not enable add-on",
            )
            with (patch.object(setup, "blender_addons_dir", return_value=addons_dir),
                  patch.object(setup, "preflight", return_value=_stub_preflight()),
                  patch.object(setup.subprocess, "run", return_value=fake_proc)):
                result = setup.install_mcp_addon(blender_binary=r"C:\Fake\blender.exe")

            self.assertFalse(result["ok"])
            self.assertEqual(result["error"], "RuntimeError: could not enable add-on")
            self.assertTrue(result["hint"])

    def test_ensure_mcp_addon_installed_skips_or_installs(self):
        """Skip install when already present and delegate to install_mcp_addon when missing."""
        present = {"installed": True, "module": "simpflow_mcp_addon", "addonPath": "a.py", "addonsDir": "d"}
        missing = {"installed": False, "module": "", "addonPath": "", "addonsDir": "d"}
        with (patch.object(setup, "preflight", return_value=_stub_preflight()),
              patch.object(setup, "detect_mcp_addon", return_value=present),
              patch.object(setup, "install_mcp_addon") as mock_install):
            skipped = setup.ensure_mcp_addon_installed(blender_binary=r"C:\Fake\blender.exe")
        self.assertTrue(skipped["ok"])
        self.assertTrue(skipped["alreadyInstalled"])
        mock_install.assert_not_called()

        with (patch.object(setup, "detect_mcp_addon", return_value=missing),
              patch.object(setup, "install_mcp_addon",
                           return_value={"ok": True, "module": "simpflow_mcp_addon", "addonPath": "a.py",
                                         "output": "ok", "error": "", "hint": ""}) as mock_install):
            installed = setup.ensure_mcp_addon_installed(blender_binary=r"C:\Fake\blender.exe")
        self.assertTrue(installed["ok"])
        self.assertFalse(installed["alreadyInstalled"])
        mock_install.assert_called_once_with(blender_binary=r"C:\Fake\blender.exe")

    def test_failed_first_install_retries_in_saved_blender_series(self):
        """An unsuccessful enable must not look installed or divert the next run to latest."""
        failed = subprocess.CompletedProcess([], 1, "", "Cannot enable")
        success = subprocess.CompletedProcess([], 0, "Enabled", "")
        for failure in (failed, subprocess.TimeoutExpired("blender", 45), OSError("Busy")):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                selected = root / "older-blender.exe"
                selected.touch()
                settings = root / "runtime.json"
                settings.write_text(json.dumps({"blenderPath": str(selected)}), encoding="utf8")
                env = {"BLENDER_PATH": "", "APPDATA": directory, "XDG_CONFIG_HOME": directory}
                with (patch.dict(os.environ, env),
                      patch.object(Path, "home", return_value=root),
                      patch.object(runtime, "RUNTIME_SETTINGS", settings),
                      patch.object(setup, "blender_version", return_value="3.6.4"),
                      patch.object(setup, "preflight", return_value=_stub_preflight()),
                      patch.object(setup.subprocess, "run", side_effect=[failure, success]) as run):
                    self.assertFalse(setup.ensure_mcp_addon_installed()["ok"])
                    self.assertFalse(setup.detect_mcp_addon()["installed"])
                    result = setup.ensure_mcp_addon_installed()
                    self.assertTrue(result["ok"])
                    self.assertFalse(result["alreadyInstalled"])
                    target = Path(result["addonPath"])
                    self.assertTrue(target.is_relative_to(root))
                    self.assertEqual(target.parts[-4:-1], ("3.6", "scripts", "addons"))
                    self.assertEqual(target.read_bytes(), setup.ADDON_SOURCE.read_bytes())
                    self.assertEqual([c.args[0][0] for c in run.call_args_list], [str(selected)] * 2)

    def test_failed_install_preserves_existing_file(self):
        """Never unlink an add-on that already existed before an unsuccessful retry."""
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            target = folder / setup.ADDON_SOURCE.name
            previous = b"# Existing local version with custom settings\n"
            target.write_bytes(previous)
            with (patch.object(setup, "blender_addons_dir", return_value=folder),
                  patch.object(setup, "preflight", return_value=_stub_preflight()),
                  patch.object(setup.subprocess, "run", side_effect=OSError("Busy"))):
                self.assertFalse(setup.install_mcp_addon("blender")["ok"])
            self.assertEqual(target.read_bytes(), previous)

    def test_launch_blender_calls_ensure_mcp_and_surfaces_addon_error(self):
        """Ensure add-on install runs before spawning Blender and surface install failures."""
        events = []

        def fake_ensure(binary):
            """Record install call ordering before Popen and return a simulated failure."""
            events.append(("ensure", binary))
            return {"ok": False, "error": "addon install failed", "hint": "install manually"}

        def fake_popen(args, **kwargs):
            """Record detached launch invocation without opening a desktop window."""
            events.append(("popen", args[0]))
            return MagicMock()

        with (patch.object(runtime, "blender", return_value=r"C:\Fake\blender.exe"),
              patch.object(runtime, "blender_version", return_value="3.0.0"),
              patch.object(setup, "ensure_mcp_addon_installed", side_effect=fake_ensure),
              patch.object(runtime.subprocess, "Popen", side_effect=fake_popen)):
            result = runtime.launch_blender(with_mcp=True)

        self.assertEqual(events, [("ensure", r"C:\Fake\blender.exe"), ("popen", r"C:\Fake\blender.exe")])
        self.assertTrue(result["launched"])
        self.assertFalse(result["addonInstalled"])
        self.assertEqual(result["addonError"], "addon install failed")
        self.assertEqual(result["addonHint"], "install manually")

    def test_multi_blender_sorting_and_persistence(self):
        """Sort discovered Blenders newest-first by probed version while honoring saved blenderPath."""
        steam = r"C:\Steam\blender.exe"
        prog = r"C:\Program Files\Blender Foundation\Blender 3.0\blender.exe"
        existing = {os.path.normcase(os.path.abspath(p)) for p in (steam, prog)}
        versions = {
            os.path.normcase(os.path.abspath(steam)): "4.3.2",
            os.path.normcase(os.path.abspath(prog)): "3.0.0",
        }
        clean_env = os.environ.copy()
        clean_env.pop("BLENDER_PATH", None)
        clean_env["ProgramFiles"] = r"C:\Program Files"
        clean_env.pop("ProgramFiles(x86)", None)
        clean_env.pop("LOCALAPPDATA", None)

        def fake_is_file(self):
            """Treat only the two synthetic Blender executables as existing files."""
            return os.path.normcase(os.path.abspath(str(self))) in existing

        def fake_glob(self, pattern):
            """Return the versioned Program Files install when scanning Blender Foundation."""
            if pattern == "Blender */blender.exe" and "Blender Foundation" in str(self):
                return [Path(prog)]
            return []

        def fake_version(binary):
            """Return mocked Blender version strings keyed by normalized path."""
            if not binary:
                return None
            return versions.get(os.path.normcase(os.path.abspath(str(binary))))

        with tempfile.TemporaryDirectory() as directory:
            rt_path = Path(directory) / "runtime.json"
            rt_path.write_text(json.dumps(dict(runtime.RUNTIME_DEFAULTS, blenderPath="")), encoding="utf8")
            with (patch.object(runtime, "RUNTIME_SETTINGS", rt_path),
                  patch.dict(os.environ, clean_env, clear=True),
                  patch.object(runtime.shutil, "which", side_effect=lambda name: steam if name == "blender" else None),
                  patch.object(Path, "is_file", fake_is_file),
                  patch.object(Path, "glob", fake_glob),
                  patch.object(runtime, "blender_version", side_effect=fake_version)):
                self.assertEqual(runtime.blender(), steam)
                installs = runtime.blender_installations()
                self.assertEqual([item["version"] for item in installs], ["4.3.2", "3.0.0"])

                rt_path.write_text(json.dumps(dict(runtime.RUNTIME_DEFAULTS, blenderPath=prog)), encoding="utf8")
                self.assertEqual(runtime.blender(), prog)
                self.assertEqual(runtime.blender_installations()[0]["version"], "4.3.2")

    def test_verified_version_ranks_above_an_unprobed_folder(self):
        """Folder numbers must not outrank a working binary with a verified version."""
        probed = runtime._parsed_version_tuple("4.3.2", "bin/blender")
        unknown = runtime._parsed_version_tuple(None, "Blender 2026.12/blender")
        self.assertGreater(probed, unknown)


class SetupServerTests(unittest.TestCase):
    """Exercise /api/setup routes on a disposable port with mocked installers."""

    def test_get_api_setup(self):
        """Serve the preflight snapshot with HTTP 200 and no debug key."""
        with isolated_setup_server() as (address, _), \
                patch.object(server, "preflight", return_value=_stub_preflight()):
            status, body = _http_call(address, "GET", "/api/setup")
            self.assertEqual(status, 200)
            self.assertIn("summary", body)
            self.assertFalse(_contains_key(body, "debug"))

    def test_post_setup_dismiss(self):
        """Persist boolean dismissed in temp SETUP_STATE and reject non-boolean values with 400."""
        with isolated_setup_server() as (address, paths), \
                patch.object(setup, "preflight", side_effect=lambda: _stub_preflight(
                    dismissed=json.loads(paths["setup"].read_text(encoding="utf8"))["dismissed"]
                    if paths["setup"].exists() else False
                )):
            status, body = _http_call(address, "POST", "/api/setup/dismiss", {"dismissed": True})
            self.assertEqual(status, 200)
            self.assertTrue(body["ok"])
            self.assertTrue(json.loads(paths["setup"].read_text(encoding="utf8"))["dismissed"])
            self.assertFalse(paths["runtime"].exists())
            self.assertFalse(paths["settings"].exists())

            for bad in ({"dismissed": "yes"}, {"dismissed": 1}, []):
                with self.subTest(bad=bad):
                    err_status, err_body = _http_call(address, "POST", "/api/setup/dismiss", bad)
                    self.assertEqual(err_status, 400)
                    self.assertIn("error", err_body)
                    self.assertTrue(json.loads(paths["setup"].read_text(encoding="utf8"))["dismissed"])

    def test_post_install_packages_and_mcp_addon(self):
        """Invoke package and add-on installers and reject non-dict JSON with 400."""
        with isolated_setup_server() as (address, _), \
                patch.object(server, "install_python_packages", return_value={"ok": True, "installed": []}) as pkg_mock, \
                patch.object(server, "install_mcp_addon", return_value={"ok": True, "module": "simpflow_mcp_addon"}) as addon_mock:
            st1, body1 = _http_call(address, "POST", "/api/setup/install-packages", {})
            self.assertEqual(st1, 200)
            self.assertTrue(body1["ok"])
            pkg_mock.assert_called_once_with()

            st2, body2 = _http_call(address, "POST", "/api/setup/install-mcp-addon", {})
            self.assertEqual(st2, 200)
            self.assertEqual(body2["module"], "simpflow_mcp_addon")
            addon_mock.assert_called_once_with()

            pkg_mock.reset_mock()
            addon_mock.reset_mock()
            for route in ("/api/setup/install-packages", "/api/setup/install-mcp-addon"):
                with self.subTest(route=route):
                    err_st, err_body = _http_call(address, "POST", route, [])
                    self.assertEqual(err_st, 400)
                    self.assertIn("error", err_body)
            pkg_mock.assert_not_called()
            addon_mock.assert_not_called()

    def test_post_install_blender_methods(self):
        """Accept auto/download methods and reject invalid methods with 400."""
        with isolated_setup_server() as (address, _), \
                patch.object(server, "launch_blender_installer", return_value={"ok": True, "launched": True}) as mock_launch:
            for method in ("auto", "download"):
                with self.subTest(method=method):
                    st, body = _http_call(address, "POST", "/api/setup/install-blender", {"method": method})
                    self.assertEqual(st, 200)
                    self.assertTrue(body["ok"])
                    mock_launch.assert_called_with(method=method)

            mock_launch.reset_mock()
            err_st, err_body = _http_call(address, "POST", "/api/setup/install-blender", {"method": "snap"})
            self.assertEqual(err_st, 400)
            self.assertIn("error", err_body)
            mock_launch.assert_not_called()

    def test_setup_cross_origin_rejected(self):
        """Reject cross-origin POST requests to setup routes with HTTP 403."""
        with isolated_setup_server() as (address, _), \
                patch.object(server, "set_setup_dismissed") as mock_dismiss:
            st, body = _http_call(address, "POST", "/api/setup/dismiss",
                                  {"dismissed": True}, origin="http://evil.example")
            self.assertEqual(st, 403)
            self.assertIn("error", body)
            mock_dismiss.assert_not_called()


class SetupCliAndBlenderAddonTests(unittest.TestCase):
    """Run CLI preflight JSON and headless Blender add-on register/unregister smoke checks."""

    def test_doctor_reports_blender_once(self):
        """The preflight report is the only source of Blender status in doctor."""
        import studio

        with (patch.object(sys, "argv", ["studio.py", "doctor"]),
              patch.object(studio, "preflight", return_value=_stub_preflight()),
              patch.object(studio, "blender", return_value="blender"),
              patch("builtins.print") as output):
            studio.main()
        self.assertEqual([c.args[0] for c in output.call_args_list],
                         setup.format_preflight_lines(_stub_preflight()))

    def test_cli_setup_check_json(self):
        """Return exit 0 and valid preflight JSON without any debug key."""
        proc = subprocess.run(
            [sys.executable, str(storage.ROOT / "studio.py"), "setup", "--check", "--json"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertIn("summary", data)
        self.assertFalse(_contains_key(data, "debug"))

    def test_startup_prefers_bundled_mcp_addon(self):
        """Ensure startup.py prioritizes simpflow_mcp_addon ahead of third-party copies."""
        text = (setup.ROOT / "src" / "blender" / "startup.py").read_text(encoding="utf8")
        self.assertIn('MCP_ADDON_MODULES = ("simpflow_mcp_addon", "blender_mcp", "addon")', text)

    def test_blender_addon_register_unregister_headless(self):
        """Verify simpflow_mcp_addon registers and unregisters cleanly without save_userpref."""
        binary = runtime.blender()
        if not binary:
            self.skipTest("Blender is not installed.")
        addon_path = setup.ADDON_SOURCE
        expr = (
            "import bpy, importlib.util; "
            f"spec = importlib.util.spec_from_file_location('simpflow_mcp_addon', {json.dumps(str(addon_path))}); "
            "mod = importlib.util.module_from_spec(spec); "
            "spec.loader.exec_module(mod); "
            "mod.register(); "
            "assert hasattr(bpy.types, 'VIEW3D_PT_simpflow_mcp'); "
            "assert hasattr(bpy.ops.blendermcp, 'start_server'); "
            "assert hasattr(bpy.ops.blendermcp, 'stop_server'); "
            "assert mod._state.running is False; "
            "mod.unregister(); "
            "assert not hasattr(bpy.types, 'VIEW3D_PT_simpflow_mcp'); "
            "print('ADDON_SMOKE_OK')"
        )
        proc = subprocess.run(
            [binary, "--background", "--factory-startup", "--python-exit-code", "1", "--python-expr", expr],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + "\n" + proc.stderr)
        self.assertIn("ADDON_SMOKE_OK", proc.stdout)
