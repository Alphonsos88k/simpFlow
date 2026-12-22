"""Small loopback-only API. Blender runs outside the request thread."""
import hashlib
import json
import os
from pathlib import Path
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock, Thread
from urllib.parse import parse_qs, urlsplit

from lib.storage import ROOT, STATE, read_json, write_json
from lib.runtime import (
    DEFAULT, DOWNLOAD, MCP_REQUIRED, OUTPUT, RUNTIME_DEFAULTS, RUNTIME_SETTINGS, SETTINGS, SOURCE,
    UPLOADS, available_styles, blender, blender_installations, blender_mcp, blender_version,
    UploadNotFoundError, clear_version_cache, debug_enabled, default_palette, isolate_capability,
    isolate_upload, launch_blender, pick_executable, render_gate, resolve_executable,
    runtime_config, save_settings, save_uploaded_image, save_uploaded_mesh, settings, render,
    sync_live_blender, validate, validate_render, validate_runtime,
)
from lib.setup import (
    install_mcp_addon,
    install_python_packages,
    launch_blender_installer,
    preflight,
    set_setup_dismissed,
)

# A checkout can run the studio alone or host the optional local office alongside it.
if (ROOT / "studio_hud" / "__init__.py").is_file():
    from studio_hud import crew, office
else:
    crew = office = None

HOST = "127.0.0.1"
PORT = 8765
TYPES = {
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".svg": "image/svg+xml",
}
_UPLOAD_MIME = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
}
_EXPORT_MIME = {
    "render.png": ("image/png", "png"),
    "render.webp": ("image/webp", "webp"),
    "render.jpg": ("image/jpeg", "jpg"),
}
_BODY_LIMITS = {
    "/api/upload": 24 * 1024 * 1024,
    "/api/upload-mesh": 66 * 1024 * 1024,
    # Employee configs: four 200-name exclude lists of up to 80 characters each.
    "/api/office": 128 * 1024,
    # Subject isolation: up to 200 keep and 200 drop circles of three floats each.
    "/api/isolate": 64 * 1024,
}
_UPLOAD_ROUTE_RE = re.compile(r"/uploads/([0-9a-f]{16}\.(png|jpe?g|webp))")
HOSTS = {f"{host}:{PORT}" for host in (HOST, "localhost")}
_FINGERPRINT_FILES = (
    "src/server.py",
    "lib/storage.py",
    "lib/runtime.py",
    "lib/locking.py",
    "lib/style_compiler.py",
    "lib/mcp_client.py",
    "lib/setup.py",
    "lib/reconstruct.py",
)
if office is not None:
    _FINGERPRINT_FILES += ("studio_hud/crew.py", "studio_hud/office.py")
lock = Lock()
# One isolation at a time: each request already has its own thread, this just caps CPU use.
isolate_lock = Lock()
job = {}


def code_fingerprint():
    """Hash core backend modules so the launcher restarts stale background servers."""
    digest = hashlib.sha256()
    for rel_path in _FINGERPRINT_FILES:
        digest.update((ROOT / rel_path).read_bytes())
    return digest.hexdigest()[:12]


FINGERPRINT = code_fingerprint()


def latest():
    """Resolve the last successful preview while another job is running."""
    name = read_json(STATE / "latest.json", "")
    if not isinstance(name, str) or not name:
        return None
    image = OUTPUT / "runs" / name / "render.png"
    return image if image.is_file() else None


def studio():
    """Expose local runtime, preferences and a cache-busted preview URL."""
    image = latest()
    preview = f"/preview.png?run={image.parent.name}" if image else None
    info = dict(status="done" if image else "idle", message="", preview=preview)
    with lock:
        current_job = dict(job)
    info.update(current_job)
    if image:
        recipe = read_json(image.with_name("recipe.json"), {})
        report = read_json(image.with_name("report.json"), {})
        if not isinstance(report, dict):
            report = {}
        raw_style = recipe.get("styleId") or recipe.get("style") or DEFAULT.get("style", "courier")
        style_id = Path(raw_style).stem if isinstance(raw_style, str) and raw_style else "courier"
        res_base = recipe.get("resolution", DEFAULT.get("resolution", 864))
        res_x = recipe.get("resolutionX", res_base)
        res_y = recipe.get("resolutionY", res_base)
        export_file = report.get("exportFile")
        if export_file not in _EXPORT_MIME:
            export_file = "render.png"
        info["rendered"] = {
            "angle": recipe.get("angle", DEFAULT.get("angle", 0)),
            "equipped": recipe.get("equipped", DEFAULT.get("equipped", True)),
            "palette": recipe.get("palette") or default_palette(),
            "detail": recipe.get("detail", DEFAULT.get("detail", "Medium")),
            "style": style_id,
            "engine": recipe.get("engine", DEFAULT.get("engine", "cycles_cpu")),
            "socket": recipe.get("socket", DEFAULT.get("socket", "head_top")),
            "pose": recipe.get("pose", DEFAULT.get("pose", "neutral")),
            "elevation": recipe.get("elevation", DEFAULT.get("elevation", 9.0)),
            "scale": recipe.get("scale", DEFAULT.get("scale", 5.05)),
            "resolution": res_base,
            "resolutionX": res_x,
            "resolutionY": res_y,
            "samples": recipe.get("samples", DEFAULT.get("samples", 10)),
            "exposure": recipe.get("exposure", DEFAULT.get("exposure", 0.0)),
            "widthScale": recipe.get("widthScale", DEFAULT.get("widthScale", 1.0)),
            "heightScale": recipe.get("heightScale", DEFAULT.get("heightScale", 1.0)),
            "cameraType": recipe.get("cameraType", "ortho"),
            "focalLength": recipe.get("focalLength", 50.0),
            "dofEnabled": recipe.get("dofEnabled", False),
            "dofFstop": recipe.get("dofFstop", 4.0),
            "qualityPreset": recipe.get("qualityPreset", "balanced"),
            "maxBounces": recipe.get("maxBounces", 8),
            "denoise": recipe.get("denoise", True),
            "adaptiveThreshold": recipe.get("adaptiveThreshold", 0.02),
            "sharpen": recipe.get("sharpen", 0.0),
            "colorLook": recipe.get("colorLook", "None"),
            "outputFormat": recipe.get("outputFormat", "PNG"),
            "lightIntensity": recipe.get("lightIntensity", 1.0),
            "rimIntensity": recipe.get("rimIntensity", 1.0),
            "lightYaw": recipe.get("lightYaw", 0),
            "transparentBg": recipe.get("transparentBg", False),
            "backgroundMode": recipe.get("backgroundMode", "studio"),
            "bgColor": recipe.get("bgColor", "#1b2030"),
            "bgColorTop": recipe.get("bgColorTop", "#0f1320"),
            "bgUploadId": recipe.get("bgUploadId", ""),
            "showBackdrop": recipe.get("showBackdrop", True),
            "showPlinth": recipe.get("showPlinth", True),
            "prompt": recipe.get("prompt", DEFAULT.get("prompt", "")),
            "projectName": recipe.get("projectName", DEFAULT.get("projectName", "Courier")),
            "sourceMode": recipe.get("sourceMode", "courier"),
            "uploadId": recipe.get("uploadId", ""),
            "customStyle": recipe.get("customStyle", ""),
            "influences": recipe.get("influences") or [],
            "directionMode": recipe.get("directionMode", "none"),
            "tweakImages": recipe.get("tweakImages") or [],
            "pivotImages": recipe.get("pivotImages") or [],
        }
        info["width"] = report.get("width", res_x)
        info["height"] = report.get("height", res_y)
        info["exportFile"] = export_file
        info["outputFormat"] = report.get("outputFormat", info["rendered"]["outputFormat"])
        info["downloadUrl"] = f"/download?run={image.parent.name}"
        if info["status"] == "done":
            detail = report.get("detail", "Medium")
            info["message"] = f'{report.get("triangles", 0):,} triangles · {detail}'
    binary = blender()
    debug = debug_enabled()
    return dict(
        officeAvailable=office is not None,
        debug=debug,
        renderNeedsMcp=not debug,
        blender=binary,
        blenderVersion=blender_version(binary),
        envOverride=bool(os.environ.get("BLENDER_PATH", "").strip()),
        mcpEnvOverride=bool(
            (os.environ.get("BLENDER_MCP_HOST") or "").strip()
            or (os.environ.get("BLENDER_MCP_PORT") or "").strip()
        ),
        download=DOWNLOAD,
        settings=settings(),
        runtime=runtime_config(),
        installations=blender_installations(),
        mcp=blender_mcp(),
        styles=available_styles(),
        isolate=isolate_capability(),
        job=info,
    )


def _compile_style_from_payload(value, allow_precompiled=False):
    """Compile a style description (or accept a precompiled dict when saving)."""
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    name = value.get("name", "")
    if not isinstance(name, str) or len(name) > 80 or any(ch in name for ch in ("\x00", "\r", "\n")):
        raise ValueError("Invalid style name")
    if allow_precompiled and isinstance(value.get("style"), dict):
        compiled = dict(value["style"])
    else:
        description = value.get("description", "")
        if (not isinstance(description, str) or not description.strip()
                or len(description) > 600 or "\x00" in description):
            raise ValueError("Expected a style description (1 to 600 characters)")
        ollama_model = value.get("ollamaModel", runtime_config().get("ollamaModel", ""))
        if (not isinstance(ollama_model, str) or len(ollama_model) > 128
                or any(ch in ollama_model for ch in ("\x00", "\r", "\n"))):
            raise ValueError("Invalid ollamaModel")
        from lib.style_compiler import compile_style_description
        compiled = compile_style_description(description.strip(), ollama_model=ollama_model.strip())
        if not isinstance(compiled, dict):
            raise RuntimeError("Style compiler returned an invalid result")
    if name.strip():
        compiled["name"] = name.strip()
    return compiled


def worker(options):
    """Publish completion or an actionable failure without losing the last image."""
    try:
        folder = render(options)
        report = read_json(folder / "report.json", {})
        detail = report.get("detail", options.get("detail", "Medium"))
        result = dict(status="done", message=f'{report.get("triangles", 0):,} triangles · {detail}')
        # Hand the finished scene to the live Blender when MCP is up; failures stay non-fatal.
        result["liveSync"] = sync_live_blender(folder)
    except Exception as error:
        result = dict(status="failed", message=str(error))
    with lock:
        job.update(result)


class Handler(BaseHTTPRequestHandler):
    """Serve only known project pages and endpoints."""

    def log_request(self, code="-", size="-"):
        """Avoid logging a new line every second for successful HUD polls."""
        if int(code) >= 400:
            super().log_request(code, size)

    def send(self, data, mime="application/json", code=200, headers=None):
        """Return JSON or raw file bytes without browser caching."""
        body = json.dumps(data).encode() if mime == "application/json" else data
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        """Restrict assets to the two public frontend directories."""
        if self.headers.get("Host") not in HOSTS:
            return self.send_error(403)
        path = urlsplit(self.path).path
        if crew is not None and path == "/api/agents":
            return self.send(crew.agents())
        if path == "/api/studio":
            return self.send(studio())
        if office is not None and path == "/api/office":
            return self.send({"config": office.load()})
        if path == "/api/setup":
            return self.send(preflight())
        if path == "/api/health":
            return self.send({
                "app": "simpFlow",
                "root": str(ROOT),
                "pid": os.getpid(),
                "fingerprint": FINGERPRINT,
                "debug": (debug := debug_enabled()),
                "renderNeedsMcp": not debug,
            })
        if path == "/courier.svg":
            return self.send(SOURCE.read_bytes(), TYPES[".svg"])
        if path == "/preview.png":
            # A tab showing an older recipe must keep its image, even in zoom.
            run = parse_qs(urlsplit(self.path).query).get("run", [""])[0]
            if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}", run):
                return self.send_error(404)
            image = OUTPUT / "runs" / run / "render.png"
            if not image.is_file():
                return self.send_error(404)
            return self.send(image.read_bytes(), "image/png")
        if path == "/download":
            run = parse_qs(urlsplit(self.path).query).get("run", [""])[0]
            if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}", run):
                return self.send_error(404)
            run_dir = OUTPUT / "runs" / run
            report = read_json(run_dir / "report.json", {})
            export_file = report.get("exportFile") if isinstance(report, dict) else None
            if export_file not in _EXPORT_MIME:
                export_file = "render.png"
            target = run_dir / export_file
            if target.resolve().parent != run_dir.resolve() or not target.is_file():
                return self.send_error(404)
            mime, ext = _EXPORT_MIME[export_file]
            return self.send(
                target.read_bytes(),
                mime,
                headers={"Content-Disposition": f'attachment; filename="simpflow-{run}.{ext}"'},
            )
        upload_match = _UPLOAD_ROUTE_RE.fullmatch(path)
        if upload_match:
            asset_id, ext = upload_match.group(1), upload_match.group(2)
            target = UPLOADS / asset_id
            if target.resolve().parent == UPLOADS.resolve() and target.is_file():
                return self.send(target.read_bytes(), _UPLOAD_MIME[ext])
            return self.send_error(404)
        if path == "/favicon.ico":
            return self.send(b"", "image/x-icon", 204)
        if office is None and (path == "/hud" or path.startswith("/hud/")):
            return self.send_error(404)
        if path == "/hud":
            self.send_response(302)
            self.send_header("Location", "/hud/")
            self.end_headers()
            return
        prefix = "/hud/" if path.startswith("/hud/") else "/"
        root = ROOT / ("studio_hud" if prefix == "/hud/" else "src") / "web"
        name = path[len(prefix):] or "index.html"
        if name and all(c.isalnum() or c in ".-_" for c in name):
            asset = root / name
            if asset.resolve().parent == root.resolve() and asset.suffix in TYPES and asset.is_file():
                return self.send(asset.read_bytes(), TYPES[asset.suffix])
        self.send_error(404)

    @staticmethod
    def _start_render(options):
        """Save core preferences and dispatch the render thread; caller must hold `lock`."""
        save_settings({key: options[key] for key in ("theme", "angle", "equipped")})
        previous_job = dict(job)
        job.pop("liveSync", None)
        job.update(status="running", message="Rendering in Blender…")
        try:
            Thread(target=worker, args=(options,)).start()
        except Exception:
            job.clear()
            job.update(previous_job)
            raise

    def do_POST(self):
        """Accept same-origin JSON settings, runtime probes, path picking or renders."""
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        if host not in HOSTS or origin not in (None, "http://" + host):
            return self.send({"error": "Local requests only"}, code=403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            max_bytes = _BODY_LIMITS.get(self.path, 16384)
            if self.headers.get_content_type() != "application/json" or not 1 <= length <= max_bytes:
                raise ValueError("Expected a valid JSON request within size limits")
            value = json.loads(self.rfile.read(length))

            # Non-blocking routes allowed during active renders (never hold `lock` across I/O or send).
            if self.path == "/api/pick-path":
                if not isinstance(value, dict):
                    raise ValueError("Expected a JSON object")
                title = value.get("title", "Select executable")
                initial = value.get("initial", "")
                kind = value.get("kind", "exe")
                if not all(isinstance(arg, str) for arg in (title, initial, kind)):
                    raise ValueError("Invalid picker arguments")
                if (len(title) > 200 or len(initial) > 512 or len(kind) > 32
                        or any(ch in arg for arg in (title, initial, kind) for ch in ("\x00", "\r", "\n"))):
                    raise ValueError("Invalid picker arguments")
                picked = pick_executable(title=title, initial=initial, kind=kind)
                return self.send({"path": picked})

            if self.path == "/api/upload":
                if not isinstance(value, dict):
                    raise ValueError("Expected a JSON object")
                return self.send(save_uploaded_image(value.get("filename", ""), value.get("dataUrl", "")))

            if self.path == "/api/isolate":
                # Isolation only rewrites the upload's hints sidecar, so it stays open during renders.
                if not isinstance(value, dict) or set(value) - {"uploadId", "hints"} or "uploadId" not in value:
                    raise ValueError('Expected {"uploadId": "...", "hints": {...} or null}')
                try:
                    with isolate_lock:
                        result = isolate_upload(value["uploadId"], value.get("hints"))
                except UploadNotFoundError as error:
                    return self.send({"error": str(error)}, code=404)
                return self.send(result)

            if self.path == "/api/upload-mesh":
                if not isinstance(value, dict):
                    raise ValueError("Expected a JSON object")
                raw = value.get("dataBase64") or value.get("dataUrl") or ""
                return self.send(save_uploaded_mesh(value.get("filename", ""), raw))

            if self.path == "/api/setup/install-packages":
                if not isinstance(value, dict):
                    raise ValueError("Expected a JSON object")
                return self.send(install_python_packages())

            if self.path == "/api/setup/install-mcp-addon":
                if not isinstance(value, dict):
                    raise ValueError("Expected a JSON object")
                return self.send(install_mcp_addon())

            if self.path == "/api/setup/install-blender":
                if not isinstance(value, dict):
                    raise ValueError("Expected a JSON object")
                method = value.get("method", "auto")
                if method not in ("auto", "download"):
                    raise ValueError("Invalid install method")
                return self.send(launch_blender_installer(method=method))

            if self.path == "/api/setup/dismiss":
                if not isinstance(value, dict):
                    raise ValueError("Expected a JSON object")
                if "dismissed" in value and type(value["dismissed"]) is not bool:
                    raise ValueError("dismissed must be a boolean")
                dismissed = value.get("dismissed", True)
                return self.send({"ok": True, "preflight": set_setup_dismissed(dismissed)})

            if self.path == "/api/blender/launch":
                if not isinstance(value, dict):
                    raise ValueError("Expected a JSON object")
                try:
                    return self.send(launch_blender(with_mcp=bool(value.get("withMcp", True))))
                except RuntimeError as error:
                    return self.send({"error": str(error)}, code=400)

            if self.path == "/api/mcp/tools":
                if not isinstance(value, dict):
                    raise ValueError("Expected a JSON object")
                cfg = validate_runtime(value) if value else runtime_config()
                from lib.mcp_client import inspect_mcp
                return self.send(inspect_mcp(cfg))

            if self.path == "/api/mcp/sync":
                if not isinstance(value, dict):
                    raise ValueError("Expected a JSON object")
                image = latest()
                if not image:
                    raise ValueError("No rendered scene available to sync")
                blend_path = image.with_name("scene.blend")
                if not blend_path.is_file():
                    raise ValueError("Latest run does not include scene.blend")
                if value:
                    unknown = set(value) - set(RUNTIME_DEFAULTS)
                    if unknown:
                        raise ValueError("Unknown runtime key")
                    cfg = validate_runtime(dict(runtime_config(), **value))
                else:
                    cfg = runtime_config()
                from lib.mcp_client import push_scene_to_blender
                return self.send(push_scene_to_blender(cfg, blend_path))

            if office is not None and self.path == "/api/office":
                # Employee configs never touch render state, so they stay available during renders.
                if not isinstance(value, dict) or set(value) != {"config"}:
                    raise ValueError('Expected {"config": {...}} or {"config": null}')
                return self.send({"config": office.save(value["config"])})

            if self.path == "/api/styles/compile":
                compiled = _compile_style_from_payload(value, allow_precompiled=False)
                return self.send({"style": compiled})

            if self.path == "/api/settings":
                # validate() accepts only theme/angle/equipped, so a `debug` key is rejected with 400.
                validated_settings = validate(value)
                with lock:
                    save_settings(validated_settings)
                return self.send(studio())

            if self.path == "/api/runtime/scan":
                if not isinstance(value, dict):
                    raise ValueError("Expected a JSON object")
                draft = validate_runtime(value) if value else None
                clear_version_cache()
                payload = studio()
                if draft is not None:
                    draft_blender = resolve_executable(draft["blenderPath"]) if draft["blenderPath"] else blender()
                    payload["probe"] = {
                        "blender": draft_blender,
                        "blenderVersion": blender_version(draft_blender),
                        "mcp": blender_mcp(draft),
                    }
                return self.send(payload)

            # Routes that mutate render state, saved runtime, or style presets return 409 while rendering.
            conflict = False
            mcp_blocked = False
            saved_meta = None
            gate = None
            if self.path == "/api/render":
                # Probe MCP before taking the lock so the socket check never blocks other requests.
                gate = render_gate()
            if self.path == "/api/runtime":
                validated_runtime = validate_runtime(value)
                with lock:
                    if job.get("status") == "running":
                        conflict = True
                    else:
                        write_json(RUNTIME_SETTINGS, validated_runtime)
                        clear_version_cache()
            elif self.path == "/api/styles/save":
                compiled = _compile_style_from_payload(value, allow_precompiled=True)
                from lib.style_compiler import save_custom_style
                with lock:
                    if job.get("status") == "running":
                        conflict = True
                    else:
                        saved_meta = save_custom_style(compiled, ROOT / "config" / "styles")
            elif self.path == "/api/render":
                with lock:
                    if job.get("status") == "running":
                        conflict = True
                    else:
                        if not blender():
                            raise ValueError("Install Blender from " + DOWNLOAD)
                        options = validate_render(settings() if value == {} else value)
                        if gate["allowed"]:
                            self._start_render(options)
                        else:
                            mcp_blocked = True
            else:
                return self.send_error(404)

            if conflict:
                return self.send({"error": "A render is already in progress"}, code=409)
            if mcp_blocked:
                # Normal mode renders only with the live Blender MCP add-on; nothing was launched.
                return self.send(dict(MCP_REQUIRED), code=409)
            payload = studio()
            if saved_meta is not None:
                payload["saved"] = saved_meta
            self.send(payload)
        except ValueError as error:
            self.send({"error": str(error)}, code=400)
        except ImportError as error:
            self.send({"error": f"Feature module unavailable: {error}"}, code=503)
        except (RuntimeError, OSError) as error:
            self.send({"error": str(error)}, code=502)


def serve():
    """Generate a fresh session cast and serve until interrupted."""
    if crew is not None:
        crew.randomize_cast()
    with ThreadingHTTPServer((HOST, PORT), Handler) as server:
        server.serve_forever()

