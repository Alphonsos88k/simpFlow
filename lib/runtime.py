"""Local Blender discovery, settings, MCP probe and immutable render runs."""
import base64
import binascii
from datetime import datetime
from functools import lru_cache
import hashlib
import inspect
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
from tempfile import NamedTemporaryFile
from uuid import uuid4
from xml.etree import ElementTree

from lib.locking import exclusive
from lib.storage import ROOT, STATE, read_json, write_json

DOWNLOAD = "https://www.blender.org/download/"
OUTPUT = ROOT / "outputs"
UPLOADS = OUTPUT / "uploads"
DEFAULT = read_json(ROOT / "config/courier.json", {})
SETTINGS = STATE / "settings.json"
RUNTIME_SETTINGS = STATE / "runtime.json"
SOURCE = ROOT / DEFAULT["source"]
COLORS = ("ink", "cream", "orange", "accent", "leather")
DEBUG_ENV = "SIMPFLOW_DEBUG"
HIDDEN_SETTINGS = ("debug",)
MCP_REQUIRED = {"error": "Open Blender with the simpFlow MCP add-on to render.", "code": "mcp_required"}
_TRUTHY = {"1", "true", "yes", "on"}
_FALSY = {"0", "false", "no", "off"}

RUNTIME_DEFAULTS = {
    "projectName": "Courier",
    "blenderPath": "",
    "mcpCommand": "",
    "mcpArgs": "",
    "mcpHost": "127.0.0.1",
    "mcpPort": 9876,
    "defaultDetail": "Medium",
    "defaultStyle": "courier",
    "defaultEngine": "cycles_cpu",
    "reconstructMode": "local_sculpt",
    "reconstructEndpoint": "",
    "ollamaModel": "",
}

_DETAIL_LEVELS = ("Low", "Medium", "High")
_ENGINES = ("cycles_cpu", "cycles_optix", "cycles_cuda", "eevee")
_SOCKETS = ("head_top", "neck", "hand_L", "hand_R")
_POSES = ("neutral", "cheer", "action")
_RECONSTRUCT_MODES = ("courier", "local_sculpt", "ai_endpoint")
_SOURCE_MODES = ("courier", "image_sculpt", "mesh_import", "ai_endpoint")
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
_MESH_EXTS = {".glb", ".gltf", ".obj"}
_HEX_COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}")
_BG_MODES = ("studio", "solid", "gradient", "image", "transparent")
_BG_DEFAULTS = {
    "backgroundMode": "studio",
    "bgColor": "#1b2030",
    "bgColorTop": "#0f1320",
    "bgUploadId": "",
    "bgImagePath": "",
}
_UPLOAD_ID_RE = re.compile(r"[0-9a-f]{16}\.(?:png|jpe?g|webp|glb|gltf|obj)")
_IMAGE_DATA_URL_RE = re.compile(r"^data:image/(png|jpeg|webp);base64,(.*)$", re.DOTALL)
_DATA_URL_PREFIX_RE = re.compile(r"^data:[^;]+;base64,(.*)$", re.DOTALL)
_MAX_IMAGE_BYTES = 16 * 1024 * 1024
_MAX_MESH_BYTES = 48 * 1024 * 1024
# Per-upload isolation hints live beside the asset as `<uploadId>.isolate.json`. The suffix
# keeps them outside _UPLOAD_ID_RE and the /uploads/ route, so they are never an asset.
ISOLATE_SUFFIX = ".isolate.json"

_STYLE_CATEGORY_ORDER = {
    "Studio": 0,
    "Stylized": 1,
    "Sculpture & Craft": 2,
    "Cinematic & Sci-Fi": 3,
    "Custom": 4,
}

_RENDER_CHOICES = {
    "detail": _DETAIL_LEVELS,
    "engine": _ENGINES,
    "socket": _SOCKETS,
    "pose": _POSES,
    "sourceMode": _SOURCE_MODES,
    "cameraType": ("ortho", "persp"),
    "qualityPreset": ("draft", "balanced", "high", "ultra"),
    "colorLook": (
        "None",
        "Low Contrast",
        "Medium Contrast",
        "Medium High Contrast",
        "High Contrast",
        "Very High Contrast",
    ),
    "outputFormat": ("PNG", "PNG16", "WEBP", "JPEG"),
    "directionMode": ("none", "tweak", "pivot"),
    "backgroundMode": _BG_MODES,
}
_RENDER_FLOATS = {
    "elevation": (-20.0, 45.0),
    "scale": (2.5, 8.5),
    "exposure": (-3.0, 3.0),
    "widthScale": (0.7, 1.4),
    "heightScale": (0.7, 1.4),
    "focalLength": (24.0, 135.0),
    "dofFstop": (1.4, 16.0),
    "lightIntensity": (0.25, 2.5),
    "rimIntensity": (0.0, 3.0),
    "sharpen": (0.0, 1.0),
    "adaptiveThreshold": (0.001, 0.1),
}
_RENDER_INTS = {
    "resolution": (256, 4096),
    "resolutionX": (256, 4096),
    "resolutionY": (256, 4096),
    "samples": (1, 512),
    "maxBounces": (1, 16),
    "lightYaw": (-180, 180),
}
_RENDER_BOOLS = {"denoise", "dofEnabled", "transparentBg", "showBackdrop", "showPlinth"}
_OPTIONAL_RENDER_KEYS = (
    {"palette", "style", "prompt", "projectName", "uploadId", "customStyle", "influences",
     "tweakImages", "pivotImages", "bgColor", "bgColorTop", "bgUploadId"}
    | set(_RENDER_CHOICES)
    | set(_RENDER_FLOATS)
    | set(_RENDER_INTS)
    | _RENDER_BOOLS
)


def _strip_quotes(text):
    """Strip outer whitespace and matching outer quote pairs."""
    cleaned = text.strip()
    while len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
        cleaned = cleaned[1:-1].strip()
    return cleaned


def _clean_text(value, field, strip_quotes=False, max_len=512, allow_newlines=False):
    """Validate and normalize a control-character-free configuration string."""
    if not isinstance(value, str) or len(value) > max_len:
        raise ValueError(f"Invalid {field}")
    forbidden = ("\x00",) if allow_newlines else ("\x00", "\r", "\n")
    if any(ch in value for ch in forbidden):
        raise ValueError(f"Invalid {field}")
    return _strip_quotes(value) if strip_quotes else value.strip()


def _version_tuple(path):
    """Extract numeric version parts from a Blender folder name for newest-first sorting."""
    return tuple(int(part) for part in re.findall(r"\d+", Path(path).parent.name))


def _parsed_version_tuple(version_str, path):
    """Parse verified probed version ahead of unverified folder-digit fallbacks."""
    if version_str:
        parts = re.findall(r"\d+", str(version_str))
        if parts:
            return (1, *(int(part) for part in parts))
    return (0, *_version_tuple(path))


def available_styles():
    """Return available style presets sorted with courier first, then by category and name."""
    styles_dir = ROOT / "config" / "styles"
    items = []
    for path in styles_dir.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            data = {}
        raw_category = data.get("category")
        category = raw_category.strip() if isinstance(raw_category, str) and raw_category.strip() else "Studio"
        items.append({
            "id": path.stem,
            "name": data.get("name", path.stem),
            "category": category,
            "path": f"config/styles/{path.name}",
        })
    items.sort(key=lambda item: (
        0 if item["id"] == "courier" else 1,
        _STYLE_CATEGORY_ORDER.get(item["category"], len(_STYLE_CATEGORY_ORDER)),
        str(item["name"]).lower(),
        item["id"],
    ))
    return items


def runtime_config():
    """Read persisted runtime settings merged over defaults."""
    config = RUNTIME_DEFAULTS.copy()
    saved = read_json(RUNTIME_SETTINGS, {})
    if isinstance(saved, dict):
        for key in RUNTIME_DEFAULTS:
            if key in saved:
                config[key] = saved[key]
    return config


def validate_runtime(value):
    """Validate and normalize runtime, Blender path, MCP and default render settings."""
    if not isinstance(value, dict) or set(value) != set(RUNTIME_DEFAULTS):
        raise ValueError("Invalid runtime configuration")
    project_name = _clean_text(value["projectName"], "projectName")
    if not project_name or len(project_name) > 100:
        raise ValueError("projectName must be 1 to 100 characters")
    blender_path = _clean_text(value["blenderPath"], "blenderPath", strip_quotes=True)
    mcp_command = _clean_text(value["mcpCommand"], "mcpCommand", strip_quotes=True)
    mcp_args = _clean_text(value["mcpArgs"], "mcpArgs")
    mcp_host = _clean_text(value["mcpHost"], "mcpHost") or "127.0.0.1"
    if not re.fullmatch(r"[A-Za-z0-9._:\[\]-]+", mcp_host):
        raise ValueError("Invalid mcpHost")
    mcp_port = value["mcpPort"]
    if type(mcp_port) is not int or not 1 <= mcp_port <= 65535:
        raise ValueError("Invalid mcpPort")
    default_detail = value["defaultDetail"]
    if default_detail not in _DETAIL_LEVELS:
        raise ValueError("Invalid defaultDetail")
    style_ids = {style["id"] for style in available_styles()}
    default_style = value["defaultStyle"]
    if not isinstance(default_style, str) or default_style not in style_ids:
        raise ValueError("Invalid defaultStyle")
    default_engine = value["defaultEngine"]
    if default_engine not in _ENGINES:
        raise ValueError("Invalid defaultEngine")
    reconstruct_mode = value["reconstructMode"]
    if reconstruct_mode not in _RECONSTRUCT_MODES:
        raise ValueError("Invalid reconstructMode")
    reconstruct_endpoint = _clean_text(value["reconstructEndpoint"], "reconstructEndpoint")
    if reconstruct_endpoint and not reconstruct_endpoint.startswith(("http://", "https://")):
        raise ValueError("reconstructEndpoint must start with http:// or https://")
    ollama_model = _clean_text(value["ollamaModel"], "ollamaModel", max_len=128)
    return {
        "projectName": project_name,
        "blenderPath": blender_path,
        "mcpCommand": mcp_command,
        "mcpArgs": mcp_args,
        "mcpHost": mcp_host,
        "mcpPort": mcp_port,
        "defaultDetail": default_detail,
        "defaultStyle": default_style,
        "defaultEngine": default_engine,
        "reconstructMode": reconstruct_mode,
        "reconstructEndpoint": reconstruct_endpoint,
        "ollamaModel": ollama_model,
    }


def resolve_executable(text):
    """Resolve an explicit file path or command name on PATH."""
    if not isinstance(text, str):
        return None
    cleaned = _strip_quotes(text)
    if not cleaned:
        return None
    candidate = Path(cleaned)
    try:
        if candidate.is_file():
            return str(candidate)
    except OSError:
        return None
    return shutil.which(cleaned)


def _write_bytes_atomic(path, raw):
    """Persist content-addressed uploads atomically without leaving partial files."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        return
    tmp_name = None
    try:
        with NamedTemporaryFile("wb", dir=path.parent, delete=False, suffix=".tmp") as stream:
            tmp_name = stream.name
            stream.write(raw)
        os.replace(tmp_name, path)
        tmp_name = None
    finally:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _clean_upload_filename(filename, fallback):
    """Strip directory components and control characters from user-supplied filenames."""
    raw = str(filename or "")
    name = Path(raw.replace("\\", "/")).name
    cleaned = "".join(ch for ch in name if ch not in ("\x00", "\r", "\n")).strip()
    return (cleaned[:120] or fallback)


def save_uploaded_image(filename, data_url):
    """Validate and archive a base64 PNG/JPEG/WEBP image under outputs/uploads."""
    if not isinstance(data_url, str):
        raise ValueError("Expected image dataUrl string")
    match = _IMAGE_DATA_URL_RE.match(data_url.strip())
    if not match:
        raise ValueError("Expected base64 data URL for PNG, JPEG, or WEBP image")
    mime_sub, payload = match.group(1), re.sub(r"\s+", "", match.group(2))
    if len(payload) > ((_MAX_IMAGE_BYTES * 4) // 3) + 16:
        raise ValueError("Image exceeds 16 MB limit")
    try:
        raw = base64.b64decode(payload, validate=True)
    except (ValueError, binascii.Error) as error:
        raise ValueError("Invalid base64 image data") from error
    if not 1 <= len(raw) <= _MAX_IMAGE_BYTES:
        raise ValueError("Image must be between 1 byte and 16 MB")

    from PIL import Image, UnidentifiedImageError

    expected_format = {"png": "PNG", "jpeg": "JPEG", "webp": "WEBP"}[mime_sub]
    ext = "jpg" if mime_sub == "jpeg" else mime_sub
    try:
        with Image.open(io.BytesIO(raw)) as probe:
            probe.verify()
            img_format = (probe.format or "").upper()
        with Image.open(io.BytesIO(raw)) as image:
            width, height = image.size
    except (UnidentifiedImageError, OSError, ValueError) as error:
        raise ValueError("Invalid image file") from error
    if img_format != expected_format or width <= 0 or height <= 0:
        raise ValueError("Image bytes do not match declared format")

    digest = hashlib.sha256(raw).hexdigest()[:16]
    asset_id = f"{digest}.{ext}"
    _write_bytes_atomic(UPLOADS / asset_id, raw)
    return {
        "assetId": asset_id,
        "filename": _clean_upload_filename(filename, f"upload.{ext}"),
        "width": width,
        "height": height,
        "url": f"/uploads/{asset_id}",
    }


def save_uploaded_mesh(filename, data_base64):
    """Validate and archive a base64 .glb/.gltf/.obj mesh under outputs/uploads."""
    if not isinstance(filename, str) or not isinstance(data_base64, str):
        raise ValueError("Expected filename and base64 mesh payload")
    clean_name = _clean_upload_filename(filename, "mesh.obj")
    ext = Path(clean_name).suffix.lower()
    if ext not in _MESH_EXTS:
        raise ValueError("Mesh must be a .glb, .gltf, or .obj file")
    stripped = data_base64.strip()
    prefix_match = _DATA_URL_PREFIX_RE.match(stripped)
    if prefix_match:
        stripped = prefix_match.group(1)
    payload = re.sub(r"\s+", "", stripped)
    if len(payload) > ((_MAX_MESH_BYTES * 4) // 3) + 16:
        raise ValueError("Mesh exceeds 48 MB limit")
    try:
        raw = base64.b64decode(payload, validate=True)
    except (ValueError, binascii.Error) as error:
        raise ValueError("Invalid base64 mesh data") from error
    if not 1 <= len(raw) <= _MAX_MESH_BYTES:
        raise ValueError("Mesh must be between 1 byte and 48 MB")

    if ext == ".glb":
        if len(raw) < 12 or raw[:4] != b"glTF":
            raise ValueError("Invalid GLB header")
    elif ext == ".gltf":
        try:
            parsed = json.loads(raw.decode("utf8"))
        except (UnicodeDecodeError, ValueError) as error:
            raise ValueError("Invalid glTF JSON") from error
        if not isinstance(parsed, dict):
            raise ValueError("Invalid glTF JSON")
    else:
        if b"\x00" in raw:
            raise ValueError("OBJ file appears to be binary")
        try:
            text = raw.decode("utf8")
        except UnicodeDecodeError as error:
            raise ValueError("OBJ file must be valid UTF-8 text") from error
        if not re.search(r"^\s*v\s+", text, re.MULTILINE):
            raise ValueError("OBJ file contains no vertex definitions")

    digest = hashlib.sha256(raw).hexdigest()[:16]
    asset_id = f"{digest}{ext}"
    _write_bytes_atomic(UPLOADS / asset_id, raw)
    return {
        "assetId": asset_id,
        "filename": clean_name,
    }


def _normalize_upload_id(value):
    """Return a trimmed, lowercase upload ID; IDs are always minted lowercase. Non-strings pass through."""
    return value.strip().lower() if isinstance(value, str) else value


class UploadNotFoundError(ValueError):
    """A well-formed upload ID that has no archived file (a 404 rather than a 400)."""


def upload_path(asset_id):
    """Resolve an archived upload asset ID strictly inside outputs/uploads."""
    if not isinstance(asset_id, str) or not _UPLOAD_ID_RE.fullmatch(asset_id):
        raise ValueError("Invalid upload assetId")
    resolved = (UPLOADS / asset_id).resolve()
    if resolved.parent != UPLOADS.resolve() or not resolved.is_file():
        raise UploadNotFoundError("Upload asset not found")
    return resolved


def isolate_sidecar(upload_id):
    """Path of an image upload's isolation-hints sidecar; never itself a valid upload ID."""
    if (not isinstance(upload_id, str) or not _UPLOAD_ID_RE.fullmatch(upload_id)
            or Path(upload_id).suffix.lower() not in _IMAGE_EXTS):
        raise ValueError("Invalid uploadId")
    path = UPLOADS / (upload_id + ISOLATE_SUFFIX)
    if path.resolve().parent != UPLOADS.resolve():
        raise ValueError("Invalid uploadId")
    return path


def _hints_are_empty(hints):
    """Treat null, {} and an all-empty normalized hint set as automatic isolation."""
    return not hints or not any(hints.values())


def _isolation_module():
    """Return lib.reconstruct when it provides the isolation API, else None (feature detection)."""
    try:
        from lib import reconstruct
    except ImportError:
        return None
    if not all(callable(getattr(reconstruct, name, None))
               for name in ("validate_hints", "isolate_subject", "cutout_preview")):
        return None
    return reconstruct


def _sculpt_accepts_hints(reconstruct):
    """True when image_to_3d_obj takes the hints keyword, so saved hints can reach the sculpt."""
    try:
        return "hints" in inspect.signature(reconstruct.image_to_3d_obj).parameters
    except (AttributeError, TypeError, ValueError):
        return False


@lru_cache(maxsize=1)
def _opencv_available():
    """Probe OpenCV once per process; GrabCut needs it, the flood fallback does not."""
    try:
        import cv2  # noqa: F401  # pylint: disable=import-outside-toplevel,unused-import
    except Exception:  # A broken OpenCV wheel can fail with more than ImportError.
        return False
    return True


def isolate_capability():
    """Report whether subject isolation works here and which method backs it."""
    return {
        "available": _isolation_module() is not None,
        "method": "grabcut" if _opencv_available() else "flood",
    }


def load_isolate_hints(upload_id):
    """Read the saved hints for an image upload; None means automatic (no or empty sidecar)."""
    try:
        path = isolate_sidecar(upload_id)
    except ValueError:
        return None
    if not path.is_file():
        return None
    saved = read_json(path, None)
    reconstruct = _isolation_module()
    if not isinstance(saved, dict) or _hints_are_empty(saved) or reconstruct is None:
        return None
    try:
        hints = reconstruct.validate_hints(saved)
    except (ValueError, TypeError):
        return None  # A hand-edited or stale sidecar falls back to automatic isolation.
    return None if _hints_are_empty(hints) else hints


def sculpt_hints(upload_id):
    """Saved hints the image sculpt can actually use; None keeps today's automatic cache key."""
    hints = load_isolate_hints(upload_id)
    if hints is None:
        return None
    reconstruct = _isolation_module()
    return hints if reconstruct is not None and _sculpt_accepts_hints(reconstruct) else None


def canonical_hints(hints):
    """Stable JSON for cache keys: sorted keys, no whitespace."""
    return json.dumps(hints, sort_keys=True, separators=(",", ":"))


def _png_data_url(image):
    """Encode a PIL image as a base64 PNG data URL."""
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def isolate_upload(upload_id, hints):
    """Isolate the subject of an image upload, persist the hints and return a cutout preview."""
    if not isinstance(upload_id, str) or not _UPLOAD_ID_RE.fullmatch(upload_id):
        raise ValueError("Invalid uploadId")
    source = upload_path(upload_id)
    if source.suffix.lower() not in _IMAGE_EXTS:
        raise ValueError("Isolation needs an image upload (.png, .jpg or .webp)")
    if hints is not None and not isinstance(hints, dict):
        raise ValueError("hints must be an object or null")
    reconstruct = _isolation_module()
    if reconstruct is None:
        raise ImportError("subject isolation is not available in lib.reconstruct")
    normalized = {} if hints is None else reconstruct.validate_hints(hints)
    if _hints_are_empty(normalized):
        normalized = {}

    from PIL import Image, ImageOps

    try:
        mask, info = reconstruct.isolate_subject(source, hints=normalized or None)
        with Image.open(source) as opened:
            image = ImageOps.exif_transpose(opened).convert("RGBA")
        if mask.size != image.size:
            mask = mask.resize(image.size, Image.NEAREST)
        preview = reconstruct.cutout_preview(image, mask, max_side=512)
    except ValueError:
        raise
    except Exception as error:
        raise RuntimeError(f"Isolation failed: {error}") from error
    info = info if isinstance(info, dict) else {}
    write_json(isolate_sidecar(upload_id), normalized)
    return {
        "uploadId": upload_id,
        "cutout": _png_data_url(preview),
        "coverage": info.get("coverage"),
        "method": info.get("method"),
    }


def launch_blender(with_mcp=True):
    """Launch desktop Blender detached from the server, loading MCP startup script when present."""
    binary = blender()
    if not binary:
        raise RuntimeError("Blender missing. Download from " + DOWNLOAD)
    addon_ok = None
    addon_error = ""
    addon_hint = ""
    if with_mcp:
        # Import lazily to avoid circular imports with lib.setup.
        from lib.setup import ensure_mcp_addon_installed

        try:
            addon_res = ensure_mcp_addon_installed(binary)
            addon_ok = bool(addon_res.get("ok"))
            addon_error = str(addon_res.get("error") or ("" if addon_ok else addon_res.get("output") or ""))
            addon_hint = str(addon_res.get("hint") or "")
        except Exception as exc:
            addon_ok = False
            addon_error = str(exc)
            addon_hint = "Open Studio Setup or Blender Preferences to install src/blender/simpflow_mcp_addon.py manually."
    args = [binary]
    startup = ROOT / "src/blender/startup.py"
    # Always pass startup.py when present so launched Blender exposes the MCP addon.
    if startup.is_file():
        args.extend(["--python", str(startup)])
    popen_kwargs = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True
    subprocess.Popen(args, **popen_kwargs)
    return {
        "launched": True,
        "blender": binary,
        "version": blender_version(binary),
        "addonInstalled": addon_ok,
        "addonError": addon_error,
        "addonHint": addon_hint,
    }


def blender_candidates(include_configured=True):
    """Discover installed Blender binaries sorted newest version first and deduplicated."""
    discovered = []
    for env_var, subfolder in (
        ("ProgramFiles", "Blender Foundation"),
        ("ProgramFiles(x86)", "Blender Foundation"),
        ("LOCALAPPDATA", "Programs/Blender Foundation"),
    ):
        if base := os.environ.get(env_var):
            discovered.extend((Path(base) / subfolder).glob("Blender */blender.exe"))
    if pf86 := os.environ.get("ProgramFiles(x86)"):
        discovered.append(Path(pf86) / "Steam/steamapps/common/Blender/blender.exe")
    if on_path := shutil.which("blender"):
        discovered.append(Path(on_path))
    discovered.extend(map(Path, (
        "/snap/bin/blender",
        "/usr/bin/blender",
        "/usr/local/bin/blender",
        "/Applications/Blender.app/Contents/MacOS/Blender",
    )))

    existing = [str(p) for p in discovered if p.is_file()]
    existing.sort(key=lambda p: _parsed_version_tuple(blender_version(p), p), reverse=True)

    ordered = []
    if include_configured:
        configured = resolve_executable(runtime_config().get("blenderPath", ""))
        if configured:
            ordered.append(configured)
    ordered.extend(existing)

    unique = []
    seen = set()
    for path in ordered:
        key = os.path.normcase(os.path.abspath(path))
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def blender():
    """Prefer BLENDER_PATH, then saved blenderPath, then auto-detected installs."""
    if override := _strip_quotes(os.environ.get("BLENDER_PATH", "")):
        return resolve_executable(override)
    if configured := _strip_quotes(runtime_config().get("blenderPath", "")):
        return resolve_executable(configured)
    candidates = blender_candidates(include_configured=False)
    return candidates[0] if candidates else None


@lru_cache(maxsize=16)
def blender_version(binary):
    """Probe each discovered Blender path once, keeping service polling inexpensive."""
    if not binary:
        return None
    try:
        result = subprocess.run([binary, "--version"], capture_output=True, text=True,
                                errors="replace", check=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"^Blender\s+([0-9]+(?:\.[0-9]+)+)", result.stdout, re.MULTILINE)
    return match.group(1) if match else None


def blender_installations():
    """Return discovered Blender paths paired with cached version strings, newest first."""
    items = [{"path": path, "version": blender_version(path)} for path in blender_candidates()]
    items.sort(
        key=lambda item: _parsed_version_tuple(item.get("version"), item.get("path", "")),
        reverse=True,
    )
    return items


def clear_version_cache():
    """Reset cached Blender --version probes after config updates or manual rescans."""
    blender_version.cache_clear()


def blender_mcp(config=None, host=None, port=None, timeout=0.12):
    """Probe local Blender MCP connectivity and report configured helper command state."""
    cfg = dict(runtime_config(), **(config or {}))
    resolved_host = (host or os.environ.get("BLENDER_MCP_HOST") or cfg.get("mcpHost") or "127.0.0.1").strip()
    if not resolved_host:
        resolved_host = "127.0.0.1"
    resolved_port = port
    if resolved_port is None:
        env_port = os.environ.get("BLENDER_MCP_PORT", "").strip()
        if env_port:
            try:
                parsed = int(env_port)
                if 1 <= parsed <= 65535:
                    resolved_port = parsed
            except ValueError:
                pass
        if resolved_port is None:
            cfg_port = cfg.get("mcpPort", RUNTIME_DEFAULTS["mcpPort"])
            resolved_port = (
                cfg_port if type(cfg_port) is int and 1 <= cfg_port <= 65535
                else RUNTIME_DEFAULTS["mcpPort"]
            )
    connected = False
    try:
        with socket.create_connection((resolved_host, resolved_port), timeout=timeout):
            connected = True
    except OSError:
        connected = False
    cmd_text = (cfg.get("mcpCommand") or "").strip()
    cmd_path = resolve_executable(cmd_text)
    return {
        "connected": connected,
        "host": resolved_host,
        "port": resolved_port,
        "command": cmd_text,
        "commandFound": bool(cmd_path),
        "commandPath": cmd_path,
        "args": (cfg.get("mcpArgs") or "").strip(),
    }


def _initial_picker_path(initial, kind):
    """Resolve a safe starting directory or file for the native OS file picker."""
    cleaned = _strip_quotes(initial) if isinstance(initial, str) else ""
    if cleaned:
        candidate = Path(cleaned)
        if not candidate.exists() and (resolved := resolve_executable(cleaned)):
            candidate = Path(resolved)
        if candidate.is_file() or candidate.is_dir():
            return str(candidate)
        if candidate.parent.is_dir():
            return str(candidate.parent)
    if kind == "blender" and os.name == "nt":
        if pf := os.environ.get("ProgramFiles", ""):
            default_dir = Path(pf) / "Blender Foundation"
            if default_dir.is_dir():
                return str(default_dir)
    return ""


def pick_executable(title="Select executable", initial="", kind="exe"):
    """Open a native file dialog for choosing an executable without blocking server state."""
    env = os.environ.copy()
    env["SF_TITLE"] = str(title or "Select executable")
    env["SF_FILTER"] = "Programs (*.exe;*.bat;*.cmd)|*.exe;*.bat;*.cmd|All files (*.*)|*.*"
    env["SF_INITIAL"] = _initial_picker_path(initial, kind)

    try:
        if os.name == "nt":
            # Pass user strings strictly via environment variables, never interpolated into script text.
            script = (
                "Add-Type -AssemblyName System.Windows.Forms\n"
                "[System.Windows.Forms.Application]::EnableVisualStyles()\n"
                "$owner = New-Object System.Windows.Forms.Form\n"
                "$owner.TopMost = $true\n"
                "$dialog = New-Object System.Windows.Forms.OpenFileDialog\n"
                "$dialog.Title = $env:SF_TITLE\n"
                "$dialog.Filter = $env:SF_FILTER\n"
                "if ($env:SF_INITIAL) {\n"
                "    if (Test-Path -LiteralPath $env:SF_INITIAL -PathType Container) {\n"
                "        $dialog.InitialDirectory = $env:SF_INITIAL\n"
                "    } elseif (Test-Path -LiteralPath $env:SF_INITIAL -PathType Leaf) {\n"
                "        $dialog.InitialDirectory = Split-Path -Parent $env:SF_INITIAL\n"
                "        $dialog.FileName = Split-Path -Leaf $env:SF_INITIAL\n"
                "    }\n"
                "}\n"
                "if ($dialog.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {\n"
                "    Write-Output $dialog.FileName\n"
                "}\n"
                "$owner.Dispose()\n"
                "$dialog.Dispose()\n"
            )
            encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-EncodedCommand", encoded],
                capture_output=True, text=True, env=env,
                creationflags=subprocess.CREATE_NO_WINDOW, timeout=300,
            )
        else:
            script = (
                "import os, tkinter as tk\n"
                "from tkinter import filedialog\n"
                "root = tk.Tk()\n"
                "root.withdraw()\n"
                "root.attributes('-topmost', True)\n"
                "opts = {'title': os.environ.get('SF_TITLE', 'Select executable')}\n"
                "initial = os.environ.get('SF_INITIAL', '')\n"
                "if initial and os.path.isdir(initial):\n"
                "    opts['initialdir'] = initial\n"
                "elif initial and os.path.isfile(initial):\n"
                "    opts['initialdir'] = os.path.dirname(initial)\n"
                "    opts['initialfile'] = os.path.basename(initial)\n"
                "print(filedialog.askopenfilename(**opts) or '')\n"
                "root.destroy()\n"
            )
            result = subprocess.run(
                [sys.executable, "-c", script],
                capture_output=True, text=True, env=env, timeout=300,
            )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    selected = result.stdout.strip()
    return selected or None


def _read_settings_file():
    """Read settings.json as a dict, treating a missing or malformed file as empty."""
    saved = read_json(SETTINGS, {})
    return saved if isinstance(saved, dict) else {}


def settings():
    """Read UI preferences, hiding developer-only keys such as `debug` from the browser."""
    saved = read_json(SETTINGS, dict(theme="night", angle=DEFAULT["angle"], equipped=DEFAULT["equipped"]))
    if isinstance(saved, dict):
        return {key: value for key, value in saved.items() if key not in HIDDEN_SETTINGS}
    return saved


def save_settings(preferences):
    """Write UI preferences while preserving hidden keys the browser can never set or drop."""
    merged = {key: value for key, value in preferences.items() if key not in HIDDEN_SETTINGS}
    existing = _read_settings_file()
    for key in HIDDEN_SETTINGS:
        if key in existing:
            merged[key] = existing[key]
    write_json(SETTINGS, merged)


def debug_enabled():
    """Resolve the hidden debug flag: SIMPFLOW_DEBUG env wins, then settings.json `debug`, else False."""
    raw = os.environ.get(DEBUG_ENV, "").strip().lower()
    if raw in _TRUTHY:
        return True
    if raw in _FALSY:
        return False
    return _read_settings_file().get("debug") is True


def render_gate(mcp=None):
    """Decide whether a render may start: normal mode needs a live Blender MCP add-on, debug does not."""
    debug = debug_enabled()
    probe = mcp if mcp is not None else blender_mcp()
    connected = bool(probe.get("connected"))
    return {
        "allowed": debug or connected,
        "debug": debug,
        "mcpConnected": connected,
        "mcp": probe,
    }


def sync_live_blender(folder, mcp=None):
    """Open a finished run's scene.blend in the live Blender when MCP is up; never raise."""
    try:
        probe = mcp if mcp is not None else blender_mcp()
        if not probe.get("connected"):
            return {"synced": False, "error": None}
        blend_path = Path(folder) / "scene.blend"
        if not blend_path.is_file():
            return {"synced": False, "error": "Render did not produce scene.blend"}
        from lib.mcp_client import push_scene_to_blender
        result = push_scene_to_blender({"mcpHost": probe.get("host"), "mcpPort": probe.get("port")}, blend_path)
        synced = bool(isinstance(result, dict) and result.get("synced"))
        return {"synced": synced, "error": None if synced else "Blender did not confirm the scene hand-off"}
    except Exception as error:  # A failed hand-off must never fail the render itself.
        return {"synced": False, "error": str(error) or type(error).__name__}


def validate(value):
    """Allow only the three preferences surfaced by the local UI."""
    if (not isinstance(value, dict) or set(value) != {"angle", "theme", "equipped"}
            or type(value["angle"]) not in (float, int) or not -180 <= value["angle"] <= 180
            or value["theme"] not in ("night", "monokai") or type(value["equipped"]) is not bool):
        raise ValueError("Invalid settings")
    return value


def default_palette():
    """Read the named fills from the same drawing used by the Blender runner."""
    fills = {node.get("id"): node.get("fill") for node in ElementTree.parse(SOURCE).iter()}
    return {key: fills[key].lower() for key in COLORS}


def _validate_pocket_entries(items, field, default_weight):
    """Validate up to 8 tweak/pivot pocket entries with optional weight and assetId."""
    if not isinstance(items, list) or len(items) > 8:
        raise ValueError(f"Invalid {field}")
    allowed_keys = {"name", "weight", "assetId"}
    cleaned = []
    for item in items:
        if not isinstance(item, dict) or set(item) - allowed_keys:
            raise ValueError(f"Invalid {field} entry")
        if "name" not in item:
            raise ValueError(f"Invalid {field} entry")
        name = _clean_text(item["name"], f"{field} name", max_len=120)
        if not name:
            raise ValueError(f"Invalid {field} name")
        weight = default_weight
        if "weight" in item:
            raw_weight = item["weight"]
            if type(raw_weight) not in (int, float) or not math.isfinite(raw_weight) or not 0 <= raw_weight <= 100:
                raise ValueError(f"Invalid {field} weight")
            weight = float(raw_weight)
        asset_id = ""
        if "assetId" in item:
            raw_asset = item["assetId"]
            if not isinstance(raw_asset, str):
                raise ValueError(f"Invalid {field} assetId")
            asset_id = _normalize_upload_id(raw_asset)
            if asset_id and not _UPLOAD_ID_RE.fullmatch(asset_id):
                raise ValueError(f"Invalid {field} assetId")
        entry = {"name": name, "weight": weight}
        if asset_id:
            entry["assetId"] = asset_id
        cleaned.append(entry)
    return cleaned


def validate_render(value):
    """Validate render requests while preserving exact compatibility for core-only callers."""
    if not isinstance(value, dict):
        raise ValueError("Invalid render options")
    unknown = set(value) - {"theme", "angle", "equipped"} - _OPTIONAL_RENDER_KEYS
    if unknown:
        raise ValueError(f"Unknown render options: {', '.join(sorted(unknown))}")
    core = {key: value[key] for key in ("theme", "angle", "equipped") if key in value}
    validated = dict(validate(core))

    if "palette" in value:
        palette = value["palette"]
        if (not isinstance(palette, dict) or set(palette) != set(COLORS)
                or not all(isinstance(color, str) and _HEX_COLOR_RE.fullmatch(color)
                           for color in palette.values())):
            raise ValueError("Expected five courier colors in #rrggbb format")
        validated["palette"] = {key: palette[key].lower() for key in COLORS}

    for key in ("bgColor", "bgColorTop"):
        if key in value:
            color = value[key]
            if not isinstance(color, str) or not _HEX_COLOR_RE.fullmatch(color):
                raise ValueError(f"Invalid {key}: expected #rrggbb hex color")
            validated[key] = color.lower()

    for key, allowed in _RENDER_CHOICES.items():
        if key in value:
            if value[key] not in allowed:
                raise ValueError(f"Invalid {key}")
            validated[key] = value[key]

    if "style" in value:
        style_ids = {style["id"] for style in available_styles()} | {"custom"}
        if not isinstance(value["style"], str) or value["style"] not in style_ids:
            raise ValueError("Invalid style")
        validated["style"] = value["style"]

    for key, (low, high) in _RENDER_FLOATS.items():
        if key in value:
            num = value[key]
            if type(num) not in (int, float) or not math.isfinite(num) or not low <= num <= high:
                raise ValueError(f"Invalid {key}")
            validated[key] = num

    for key, (low, high) in _RENDER_INTS.items():
        if key in value:
            num = value[key]
            if type(num) is not int or not low <= num <= high:
                raise ValueError(f"Invalid {key}")
            validated[key] = num

    for key in _RENDER_BOOLS:
        if key in value:
            if type(value[key]) is not bool:
                raise ValueError(f"Invalid {key}")
            validated[key] = value[key]

    if "prompt" in value:
        prompt = value["prompt"]
        if not isinstance(prompt, str) or len(prompt) > 1000 or "\x00" in prompt:
            raise ValueError("Invalid prompt")
        validated["prompt"] = prompt

    if "customStyle" in value:
        custom_style = value["customStyle"]
        if not isinstance(custom_style, str) or len(custom_style) > 600 or "\x00" in custom_style:
            raise ValueError("Invalid customStyle")
        validated["customStyle"] = custom_style

    if "uploadId" in value:
        upload_id = _normalize_upload_id(value["uploadId"])
        if not isinstance(upload_id, str):
            raise ValueError("Invalid uploadId")
        # The studio sends an empty uploadId for the built-in courier; treat it as absent.
        if upload_id:
            if not _UPLOAD_ID_RE.fullmatch(upload_id):
                raise ValueError("Invalid uploadId")
            validated["uploadId"] = upload_id

    if "bgUploadId" in value:
        bg_upload_id = _normalize_upload_id(value["bgUploadId"])
        if not isinstance(bg_upload_id, str):
            raise ValueError("Invalid bgUploadId")
        if bg_upload_id and not _UPLOAD_ID_RE.fullmatch(bg_upload_id):
            raise ValueError("Invalid bgUploadId")
        validated["bgUploadId"] = bg_upload_id

    if validated.get("backgroundMode") == "image":
        if not validated.get("bgUploadId"):
            raise ValueError("Choose a background image before rendering in Custom image mode.")
        bg_path = upload_path(validated["bgUploadId"])
        if bg_path.suffix.lower() not in _IMAGE_EXTS:
            raise ValueError("Background image must be a .png, .jpg, or .webp upload")

    if "influences" in value:
        influences = value["influences"]
        if not isinstance(influences, list) or len(influences) > 8:
            raise ValueError("Invalid influences")
        cleaned_influences = []
        for item in influences:
            if not isinstance(item, dict) or set(item) != {"name", "weight"}:
                raise ValueError("Invalid influence entry")
            name = _clean_text(item["name"], "influence name", max_len=120)
            if not name:
                raise ValueError("Invalid influence name")
            weight = item["weight"]
            if type(weight) not in (int, float) or not math.isfinite(weight) or not 0 <= weight <= 100:
                raise ValueError("Invalid influence weight")
            cleaned_influences.append({"name": name, "weight": float(weight)})
        validated["influences"] = cleaned_influences

    if "tweakImages" in value:
        validated["tweakImages"] = _validate_pocket_entries(value["tweakImages"], "tweakImages", default_weight=50.0)

    if "pivotImages" in value:
        validated["pivotImages"] = _validate_pocket_entries(value["pivotImages"], "pivotImages", default_weight=100.0)

    tweak_images = validated.get("tweakImages") or []
    pivot_images = validated.get("pivotImages") or []
    direction_mode = validated.get("directionMode")
    if tweak_images and pivot_images:
        raise ValueError("Cannot combine tweakImages and pivotImages; use only one pocket")
    if direction_mode == "pivot" and tweak_images:
        raise ValueError("directionMode 'pivot' cannot include tweakImages")
    if direction_mode == "tweak" and pivot_images:
        raise ValueError("directionMode 'tweak' cannot include pivotImages")

    if "projectName" in value:
        project_name = _clean_text(value["projectName"], "projectName", max_len=100)
        if not project_name:
            raise ValueError("Invalid projectName")
        validated["projectName"] = project_name

    return validated


def build_key(binary, palette=None, source_mode="courier", upload_file=None, hints=None):
    """Invalidate the baked checkpoint when geometry, input, isolation, baker or Blender changes."""
    digest = hashlib.sha256()
    digest.update(f"{binary}:{Path(binary).stat().st_mtime_ns}".encode())
    if source_mode == "courier":
        for filename in (DEFAULT["source"], "src/blender/character.py", "src/blender/bake.py", "src/blender/run.py"):
            digest.update((ROOT / filename).read_bytes())
        # The source bytes already capture default colors. Keep the original cache key.
        if palette is not None and palette != default_palette():
            for key in COLORS:
                digest.update(palette[key].encode("ascii"))
        return digest.hexdigest()[:16]

    digest.update(source_mode.encode("ascii"))
    if upload_file is not None:
        digest.update(Path(upload_file).read_bytes())
    # Automatic isolation adds nothing, so caches built before isolation hints stay valid.
    if not _hints_are_empty(hints):
        digest.update(b"isolate:" + canonical_hints(hints).encode("utf8"))
    for filename in ("src/blender/bake.py", "src/blender/run.py", "lib/reconstruct.py", "lib/sculpt.py", "lib/body.py"):
        file_path = ROOT / filename
        if file_path.is_file():
            digest.update(file_path.read_bytes())
    return digest.hexdigest()[:16]


def _unpack_reconstruct(result):
    """Read mesh and optional texture paths returned by lib.reconstruct."""
    if not isinstance(result, dict):
        raise RuntimeError("Reconstruction did not produce a valid result")
    mesh = result.get("mesh") or result.get("meshPath")
    if not mesh:
        raise RuntimeError("Reconstruction did not produce a mesh")
    texture = result.get("texture") if "texture" in result else result.get("texturePath")
    return str(mesh), (str(texture) if texture else None)


def render(options):
    """Exclude concurrent writers to the same local Blender cache."""
    with exclusive(STATE / "render.lock"):
        return _render(validate_render(options))


def _render(options):
    """Save a recipe per snap and run Blender synchronously in an isolated process."""
    binary = blender()
    if not binary:
        raise RuntimeError("Blender missing. Download from " + DOWNLOAD)
    rt = runtime_config()
    palette = options.get("palette") or default_palette()
    source_mode = options.get("sourceMode", "courier")
    upload_id = options.get("uploadId", "")
    direction_mode = options.get("directionMode", "none")
    tweak_images = options.get("tweakImages", [])
    pivot_images = options.get("pivotImages", [])
    if (direction_mode == "pivot" and pivot_images
            and source_mode in ("image_sculpt", "ai_endpoint") and not upload_id):
        pivot_asset = next((item.get("assetId", "") for item in pivot_images if item.get("assetId")), "")
        if pivot_asset:
            upload_id = pivot_asset
    mesh_path = None
    texture_path = None
    up_path = None
    hints = None

    if source_mode in ("image_sculpt", "mesh_import", "ai_endpoint"):
        if not upload_id:
            raise ValueError(f"uploadId is required for sourceMode={source_mode}")
        up_path = upload_path(upload_id)
        ext = up_path.suffix.lower()
        if source_mode == "mesh_import" and ext not in _MESH_EXTS:
            raise ValueError("mesh_import requires a .glb, .gltf, or .obj upload")
        if source_mode in ("image_sculpt", "ai_endpoint") and ext not in _IMAGE_EXTS:
            raise ValueError(f"{source_mode} requires a .png, .jpg, or .webp upload")
        if source_mode == "image_sculpt":
            hints = sculpt_hints(upload_id)
        key = build_key(binary, palette, source_mode=source_mode, upload_file=up_path, hints=hints)
    else:
        key = build_key(binary, palette)

    cache = OUTPUT / "assets" / key
    cache.mkdir(parents=True, exist_ok=True)
    folder = OUTPUT / "runs" / (datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid4().hex[:6])
    folder.mkdir(parents=True)

    if source_mode == "image_sculpt":
        from lib.reconstruct import image_to_3d_obj
        recon_dir = cache / "reconstruct"
        recon_dir.mkdir(parents=True, exist_ok=True)
        extra = {"hints": hints} if hints else {}
        mesh_path, texture_path = _unpack_reconstruct(image_to_3d_obj(up_path, recon_dir, **extra))
    elif source_mode == "mesh_import":
        mesh_path = str(up_path)
        texture_path = None
    elif source_mode == "ai_endpoint":
        endpoint = (rt.get("reconstructEndpoint") or "").strip()
        if not endpoint:
            raise ValueError("Configure reconstructEndpoint in Settings before using ai_endpoint mode")
        from lib.reconstruct import reconstruct_via_endpoint
        recon_dir = cache / "reconstruct"
        recon_dir.mkdir(parents=True, exist_ok=True)
        mesh_path, texture_path = _unpack_reconstruct(reconstruct_via_endpoint(up_path, recon_dir, endpoint))

    styles = {style["id"]: style["path"] for style in available_styles()}
    default_style_id = rt.get("defaultStyle") or Path(DEFAULT.get("style", "config/styles/courier.json")).stem
    style_id = options.get("style") or default_style_id
    if style_id == "custom":
        from lib.style_compiler import compile_style_description
        description = options.get("customStyle") or options.get("prompt") or "studio character"
        compiled = compile_style_description(description, ollama_model=rt.get("ollamaModel", ""))
        custom_style_file = folder / "custom_style.json"
        write_json(custom_style_file, compiled)
        style_path = str(custom_style_file)
        style_cfg = compiled if isinstance(compiled, dict) else {}
    else:
        if style_id not in styles and styles:
            style_id = "courier" if "courier" in styles else next(iter(styles))
        style_path = styles.get(style_id, DEFAULT.get("style", "config/styles/courier.json"))
        style_cfg = read_json(ROOT / style_path, {})
        if not isinstance(style_cfg, dict):
            style_cfg = {}

    style_render = style_cfg.get("render", {}) if isinstance(style_cfg.get("render"), dict) else {}
    style_camera = style_cfg.get("camera", {}) if isinstance(style_cfg.get("camera"), dict) else {}
    res_base = options.get("resolution", style_render.get("resolution", DEFAULT.get("resolution", 864)))
    res_x = options.get("resolutionX", res_base)
    res_y = options.get("resolutionY", res_base)

    # backgroundMode wins when provided; legacy callers omitting it still promote transparentBg=True.
    raw_bg_mode = options.get("backgroundMode")
    if raw_bg_mode is None:
        transparent_bg = bool(options.get("transparentBg", DEFAULT.get("transparentBg", False)))
        bg_mode = "transparent" if transparent_bg else DEFAULT.get("backgroundMode", _BG_DEFAULTS["backgroundMode"])
    elif raw_bg_mode == "transparent":
        bg_mode = "transparent"
        transparent_bg = True
    else:
        bg_mode = raw_bg_mode
        transparent_bg = False

    bg_color = options.get("bgColor", DEFAULT.get("bgColor", _BG_DEFAULTS["bgColor"]))
    bg_color_top = options.get("bgColorTop", DEFAULT.get("bgColorTop", _BG_DEFAULTS["bgColorTop"]))
    bg_upload_id = options.get("bgUploadId", DEFAULT.get("bgUploadId", _BG_DEFAULTS["bgUploadId"]))
    bg_image_path = ""
    if bg_mode == "image" and bg_upload_id:
        bg_path = upload_path(bg_upload_id)
        if bg_path.suffix.lower() not in _IMAGE_EXTS:
            raise ValueError("Background image must be a .png, .jpg, or .webp upload")
        bg_image_path = str(bg_path)

    recipe = folder / "recipe.json"
    recipe_data = dict(
        DEFAULT,
        angle=options["angle"],
        equipped=options["equipped"],
        asset=key,
        palette=palette,
        detail=options.get("detail") or rt.get("defaultDetail") or DEFAULT.get("detail", "Medium"),
        style=style_path,
        styleId=style_id,
        engine=options.get("engine") or rt.get("defaultEngine") or DEFAULT.get("engine", "cycles_cpu"),
        socket=options.get("socket", DEFAULT.get("socket", "head_top")),
        pose=options.get("pose", DEFAULT.get("pose", "neutral")),
        elevation=options.get("elevation", style_camera.get("elevation", DEFAULT.get("elevation", 9.0))),
        scale=options.get("scale", style_camera.get("scale", DEFAULT.get("scale", 5.05))),
        resolution=res_base,
        resolutionX=res_x,
        resolutionY=res_y,
        samples=options.get("samples", style_render.get("samples", DEFAULT.get("samples", 10))),
        exposure=options.get("exposure", style_render.get("exposure", DEFAULT.get("exposure", 0.0))),
        widthScale=options.get("widthScale", DEFAULT.get("widthScale", 1.0)),
        heightScale=options.get("heightScale", DEFAULT.get("heightScale", 1.0)),
        cameraType=options.get("cameraType", style_camera.get("type", DEFAULT.get("cameraType", "ortho"))),
        focalLength=options.get("focalLength", style_camera.get("focalLength", DEFAULT.get("focalLength", 50.0))),
        dofEnabled=options.get("dofEnabled", DEFAULT.get("dofEnabled", False)),
        dofFstop=options.get("dofFstop", DEFAULT.get("dofFstop", 4.0)),
        qualityPreset=options.get("qualityPreset", DEFAULT.get("qualityPreset", "balanced")),
        maxBounces=options.get("maxBounces", style_render.get("maxBounces", DEFAULT.get("maxBounces", 8))),
        denoise=options.get("denoise", style_render.get("denoise", DEFAULT.get("denoise", True))),
        adaptiveThreshold=options.get("adaptiveThreshold", style_render.get("adaptiveThreshold", DEFAULT.get("adaptiveThreshold", 0.02))),
        sharpen=options.get("sharpen", DEFAULT.get("sharpen", 0.0)),
        colorLook=options.get("colorLook", DEFAULT.get("colorLook", "None")),
        outputFormat=options.get("outputFormat", DEFAULT.get("outputFormat", "PNG")),
        lightIntensity=options.get("lightIntensity", DEFAULT.get("lightIntensity", 1.0)),
        rimIntensity=options.get("rimIntensity", DEFAULT.get("rimIntensity", 1.0)),
        lightYaw=options.get("lightYaw", DEFAULT.get("lightYaw", 0)),
        transparentBg=transparent_bg,
        backgroundMode=bg_mode,
        bgColor=bg_color,
        bgColorTop=bg_color_top,
        bgUploadId=bg_upload_id,
        bgImagePath=bg_image_path,
        showBackdrop=options.get("showBackdrop", DEFAULT.get("showBackdrop", True)),
        showPlinth=options.get("showPlinth", DEFAULT.get("showPlinth", True)),
        prompt=options.get("prompt", DEFAULT.get("prompt", "")),
        projectName=options.get("projectName") or rt.get("projectName") or DEFAULT.get("projectName", "Courier"),
        sourceMode=source_mode,
        uploadId=upload_id,
        customStyle=options.get("customStyle", ""),
        influences=options.get("influences", []),
        directionMode=direction_mode,
        tweakImages=tweak_images,
        pivotImages=pivot_images,
        meshPath=mesh_path,
        texturePath=texture_path,
    )
    if hints:
        recipe_data["isolateHints"] = hints
    write_json(recipe, recipe_data)

    timeout = 1800 if max(res_x, res_y) >= 2048 or options.get("samples", 0) >= 128 else 1200
    log = folder / "blender.log"
    with log.open("w") as stream:
        result = subprocess.run([binary, "--background", "--factory-startup", "--python-exit-code", "1",
                                 "--python", str(ROOT / "src/blender/run.py"), "--", str(recipe), str(cache)],
                                stdout=stream, stderr=subprocess.STDOUT, timeout=timeout)
    if result.returncode or not (folder / "report.json").is_file() or not (folder / "render.png").is_file():
        raise RuntimeError(f"Blender failed. See {log.relative_to(ROOT)}")
    write_json(STATE / "latest.json", folder.name)
    return folder

