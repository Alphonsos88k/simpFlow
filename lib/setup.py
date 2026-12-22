"""Semi-automatic setup preflight checks and guided installers for simpFlow.

Persists splash dismissal separately in ``.studio/setup.json`` so ``runtime.json``
(12-key contract) and ``settings.json`` (3-key UI + hidden ``debug`` contract) stay
untouched. Read-only ``preflight()`` never mutates state or exposes ``debug``.
"""

from __future__ import annotations

from functools import lru_cache
import importlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile
import time
from typing import Any
import webbrowser

from lib.storage import ROOT, STATE, read_json, write_json
from lib.runtime import DOWNLOAD, blender, blender_installations, blender_mcp, blender_version

SETUP_STATE = STATE / "setup.json"
REQUIRED_PACKAGES = (("PIL", "pillow"), ("numpy", "numpy"))
ALLOWED_PIP_PACKAGES = frozenset({"pillow", "numpy"})
ADDON_SOURCE = ROOT / "src" / "blender" / "simpflow_mcp_addon.py"
ADDON_MODULE = "simpflow_mcp_addon"

_INSTALL_NOISE_RE = re.compile(
    r"^(?:TBBmalloc:|Blender\s+\d+\.\d+|Read prefs:|Blender quit|AL lib:)",
    re.IGNORECASE,
)

# Prefer simpFlow's bundled add-on module name when multiple files exist.
_ADDON_CANDIDATES = (
    ("simpflow_mcp_addon.py", "simpflow_mcp_addon"),
    ("blender_mcp.py", "blender_mcp"),
    ("blender_mcp/__init__.py", "blender_mcp"),
    ("addon.py", "addon"),
)

# Four readiness slots reported by summary.readyCount / summary.totalCount:
# 1. python + required packages, 2. Blender installed, 3. MCP add-on installed, 4. MCP live.
_TOTAL_READINESS_CHECKS = 4


def blender_addons_dir(blender_binary: str | None = None, version: str | None = None) -> Path | None:
    """Return the OS user add-ons directory for a Blender ``<major>.<minor>`` series."""
    ver = version if version else blender_version(blender_binary or blender())
    if not ver:
        return None
    match = re.search(r"(\d+)\.(\d+)", str(ver))
    if not match:
        return None
    series = f"{match.group(1)}.{match.group(2)}"

    if os.name == "nt":
        appdata = os.environ.get("APPDATA", "").strip()
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return base / "Blender Foundation" / "Blender" / series / "scripts" / "addons"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Blender" / series / "scripts" / "addons"
    xdg_config = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg_config) if xdg_config else Path.home() / ".config"
    return base / "blender" / series / "scripts" / "addons"


def detect_mcp_addon(blender_binary: str | None = None, version: str | None = None) -> dict[str, Any]:
    """Check whether a compatible Blender MCP add-on file exists in the user add-ons folder."""
    addons_dir = blender_addons_dir(blender_binary=blender_binary, version=version)
    if addons_dir is None:
        return {"installed": False, "module": "", "addonPath": "", "addonsDir": ""}

    for rel_path, module in _ADDON_CANDIDATES:
        candidate = addons_dir / rel_path
        if candidate.is_file():
            return {
                "installed": True,
                "module": module,
                "addonPath": str(candidate),
                "addonsDir": str(addons_dir),
            }
    return {"installed": False, "module": "", "addonPath": "", "addonsDir": str(addons_dir)}


def detect_package_manager() -> dict[str, Any]:
    """Detect a supported OS package manager that can install Blender."""
    if os.name == "nt":
        if shutil.which("winget"):
            return {
                "available": True,
                "id": "winget",
                "label": "winget",
                "command": [
                    "winget",
                    "install",
                    "--id",
                    "BlenderFoundation.Blender",
                    "-e",
                    "--accept-source-agreements",
                ],
            }
        return {"available": False, "id": "", "label": "", "command": []}

    if sys.platform == "darwin":
        if shutil.which("brew"):
            return {
                "available": True,
                "id": "brew",
                "label": "Homebrew",
                "command": ["brew", "install", "--cask", "blender"],
            }
        return {"available": False, "id": "", "label": "", "command": []}

    for pm_id, label, command in (
        ("flatpak", "Flatpak", ["flatpak", "install", "-y", "flathub", "org.blender.Blender"]),
        ("apt", "apt", ["sudo", "apt", "install", "-y", "blender"]),
        ("dnf", "dnf", ["sudo", "dnf", "install", "-y", "blender"]),
        ("pacman", "pacman", ["sudo", "pacman", "-S", "--noconfirm", "blender"]),
    ):
        if shutil.which(pm_id):
            return {"available": True, "id": pm_id, "label": label, "command": command}
    return {"available": False, "id": "", "label": "", "command": []}


@lru_cache(maxsize=1)
def detect_gpu() -> dict[str, Any]:
    """Probe NVIDIA GPU info (1.5s cap) and Ollama availability once per process."""
    has_gpu = False
    name = ""
    vram = ""
    smi = shutil.which("nvidia-smi")
    if smi:
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            result = subprocess.run(
                [smi, "--query-gpu=name,memory.total", "--format=csv,noheader"],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=1.5,
                creationflags=flags,
            )
            if result.returncode == 0:
                first_line = next(
                    (line.strip() for line in result.stdout.splitlines() if line.strip()),
                    "",
                )
                if first_line:
                    parts = [part.strip() for part in first_line.split(",", 1)]
                    has_gpu = True
                    name = parts[0]
                    vram = parts[1] if len(parts) > 1 else ""
        except (OSError, subprocess.SubprocessError):
            pass

    ollama_path = shutil.which("ollama") or ""
    return {
        "hasGpu": has_gpu,
        "name": name,
        "vram": vram,
        "ollamaAvailable": bool(ollama_path),
        "ollamaPath": ollama_path,
    }


def _read_setup_state() -> dict[str, Any]:
    """Read ``.studio/setup.json`` safely with first-launch defaults."""
    saved = read_json(SETUP_STATE, {})
    if not isinstance(saved, dict):
        return {"dismissed": False, "updatedAt": None}
    updated = saved.get("updatedAt")
    return {
        "dismissed": saved.get("dismissed") is True,
        "updatedAt": updated if type(updated) in (int, float) else None,
    }


def _read_startup_status() -> dict[str, Any] | None:
    """Read ``.studio/mcp_startup.json`` written by Blender's startup hook, if valid."""
    saved = read_json(STATE / "mcp_startup.json", None)
    return saved if isinstance(saved, dict) else None


def _summarize_install_error(
    stdout: str,
    stderr: str,
    returncode: int | None = None,
) -> str:
    """Strip noisy Blender startup lines and return the meaningful error snippet (<=300 chars)."""
    meaningful = []
    for raw_line in f"{stdout or ''}\n{stderr or ''}".splitlines():
        line = raw_line.strip()
        if not line or _INSTALL_NOISE_RE.match(line):
            continue
        meaningful.append(line)
    if meaningful:
        summary = "\n".join(meaningful)
        return summary if len(summary) <= 300 else summary[:297].rstrip() + "..."
    if returncode is not None and returncode != 0:
        return f"Blender exited with code {returncode} without reporting a specific error."
    return ""


def set_setup_dismissed(dismissed: bool = True) -> dict[str, Any]:
    """Atomically save setup splash dismissal state and return a fresh preflight snapshot."""
    write_json(SETUP_STATE, {"dismissed": bool(dismissed), "updatedAt": time.time()})
    return preflight()


def _check_packages() -> dict[str, Any]:
    """Check required Python dependencies via ``importlib.util.find_spec``."""
    items = []
    missing = []
    for import_name, package_name in REQUIRED_PACKAGES:
        try:
            found = importlib.util.find_spec(import_name) is not None
        except (ImportError, ValueError):
            found = False
        items.append({"importName": import_name, "packageName": package_name, "ok": found})
        if not found:
            missing.append(package_name)
    return {"ok": not missing, "items": items, "missing": missing}


def preflight() -> dict[str, Any]:
    """Return a read-only setup readiness report without exposing hidden ``debug`` state."""
    python_info = {
        "ok": sys.version_info >= (3, 10),
        "version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "executable": sys.executable,
    }
    packages_info = _check_packages()

    binary = blender() or ""
    version = (blender_version(binary) or "") if binary else ""
    blender_info = {
        "ok": bool(binary),
        "path": binary,
        "version": version,
        "installations": blender_installations(),
        "downloadUrl": DOWNLOAD,
        "packageManager": detect_package_manager(),
    }

    addon_info = detect_mcp_addon(binary or None, version or None)
    mcp_probe = blender_mcp()
    mcp_addon = {
        "installed": addon_info["installed"],
        "module": addon_info["module"],
        "addonPath": addon_info["addonPath"],
        "addonsDir": addon_info["addonsDir"],
        "bundledAvailable": ADDON_SOURCE.is_file(),
        "connected": bool(mcp_probe.get("connected")),
        "host": str(mcp_probe.get("host") or "127.0.0.1"),
        "port": int(mcp_probe.get("port") or 9876),
        "commandFound": bool(mcp_probe.get("commandFound")),
        "command": str(mcp_probe.get("command") or ""),
        "uvxAvailable": bool(shutil.which("uvx")),
        "startupStatus": _read_startup_status(),
    }

    missing_steps = []
    if not python_info["ok"]:
        missing_steps.append("python")
    if not packages_info["ok"]:
        missing_steps.append("packages")
    if not blender_info["ok"]:
        missing_steps.append("blender")
    if not mcp_addon["installed"]:
        missing_steps.append("mcp_addon")

    core_ready = (
        python_info["ok"]
        and packages_info["ok"]
        and blender_info["ok"]
        and mcp_addon["installed"]
    )
    connected = mcp_addon["connected"]
    dismissed = _read_setup_state()["dismissed"]
    ready_count = sum(
        1
        for ok in (
            python_info["ok"] and packages_info["ok"],
            blender_info["ok"],
            mcp_addon["installed"],
            connected,
        )
        if ok
    )

    return {
        "python": python_info,
        "packages": packages_info,
        "blender": blender_info,
        "mcpAddon": mcp_addon,
        "gpu": dict(detect_gpu()),
        "summary": {
            "ready": core_ready and connected,
            "coreReady": core_ready,
            "dismissed": dismissed,
            "showSplash": not dismissed,
            "missingSteps": missing_steps,
            "readyCount": ready_count,
            "totalCount": _TOTAL_READINESS_CHECKS,
        },
    }


def _combine_output(stdout: str, stderr: str) -> str:
    """Merge subprocess stdout and stderr into a clean single string."""
    parts = [part.strip() for part in (stdout or "", stderr or "") if part and part.strip()]
    return "\n".join(parts)


def install_python_packages() -> dict[str, Any]:
    """Install only missing allowlisted Python packages via the current interpreter's pip."""
    missing = _check_packages()["missing"]
    disallowed = [pkg for pkg in missing if pkg not in ALLOWED_PIP_PACKAGES]
    if disallowed:
        raise ValueError(f"Package installation not allowed: {', '.join(disallowed)}")
    if not missing:
        return {
            "ok": True,
            "installed": [],
            "output": "All required packages are already installed.",
            "preflight": preflight(),
        }

    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", *missing],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=180,
            creationflags=flags,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "ok": False,
            "installed": [],
            "output": f"Failed to run pip install: {exc}",
            "preflight": preflight(),
        }

    output = _combine_output(result.stdout, result.stderr)
    ok = result.returncode == 0
    if ok:
        importlib.invalidate_caches()
    return {
        "ok": ok,
        "installed": list(missing) if ok else [],
        "output": output or ("Installed packages successfully." if ok else "pip install failed."),
        "preflight": preflight(),
    }


def _publish_addon(raw: bytes, target: Path) -> os.stat_result:
    """Publish a complete file and return its identity for rollback on enable failure."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = None
    try:
        with NamedTemporaryFile("wb", dir=target.parent, delete=False, suffix=".tmp") as handle:
            tmp_name = handle.name
            handle.write(raw)
        copied = os.stat(tmp_name)
        os.replace(tmp_name, target)
        tmp_name = None
        return copied
    finally:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _rollback_addon(target: Path, copied: os.stat_result, previous: bytes | None) -> None:
    """Restore the user's previous file only while our own publication is still intact."""
    try:
        if os.path.samestat(target.stat(), copied) and target.read_bytes() == ADDON_SOURCE.read_bytes():
            if previous is None:
                target.unlink()
            else:
                _publish_addon(previous, target)
    except OSError:
        # Keep the original Blender failure visible if the path is locked or gone.
        pass


def install_mcp_addon(blender_binary: str | None = None) -> dict[str, Any]:
    """Copy ``simpflow_mcp_addon.py`` into Blender's add-ons dir and enable it headlessly."""
    binary = blender_binary or blender()
    if not binary:
        msg = "Blender is not installed."
        return {
            "ok": False,
            "module": ADDON_MODULE,
            "addonPath": "",
            "output": msg,
            "error": msg,
            "hint": f"Install Blender from {DOWNLOAD} or select its path in Settings, then retry.",
            "preflight": preflight(),
        }
    if not ADDON_SOURCE.is_file():
        msg = f"Bundled add-on not found at {ADDON_SOURCE}."
        return {
            "ok": False,
            "module": ADDON_MODULE,
            "addonPath": "",
            "output": msg,
            "error": msg,
            "hint": "Restore src/blender/simpflow_mcp_addon.py from the repository and retry.",
            "preflight": preflight(),
        }
    addons_dir = blender_addons_dir(binary)
    if addons_dir is None:
        msg = "Could not determine Blender's user add-ons directory."
        return {
            "ok": False,
            "module": ADDON_MODULE,
            "addonPath": "",
            "output": msg,
            "error": msg,
            "hint": (
                f"Verify Blender reports a version with --version, or install {ADDON_SOURCE} "
                "manually via Blender -> Edit -> Preferences -> Add-ons -> Install."
            ),
            "preflight": preflight(),
        }

    target = addons_dir / f"{ADDON_MODULE}.py"
    try:
        previous = target.read_bytes() if target.exists() else None
        copied = _publish_addon(ADDON_SOURCE.read_bytes(), target)
    except OSError as exc:
        msg = f"Failed to copy add-on to {target}: {exc}"
        return {
            "ok": False,
            "module": ADDON_MODULE,
            "addonPath": str(target),
            "output": msg,
            "error": msg,
            "hint": (
                f"Check write permissions for {addons_dir}, or install {ADDON_SOURCE} "
                "manually via Blender -> Edit -> Preferences -> Add-ons -> Install."
            ),
            "preflight": preflight(),
        }

    # Pass ADDON_SOURCE (never target) so fallback addon_install cannot hit SameFileError.
    source_literal = json.dumps(str(ADDON_SOURCE))
    expr = (
        "import addon_utils, bpy; "
        "addon_utils.modules_refresh(); "
        f"('{ADDON_MODULE}' in [m.__name__ for m in addon_utils.modules()]) or "
        f"(bpy.ops.preferences.addon_install(filepath={source_literal}, overwrite=True), addon_utils.modules_refresh()); "
        f"res = bpy.ops.preferences.addon_enable(module='{ADDON_MODULE}'); "
        f"assert '{ADDON_MODULE}' in bpy.context.preferences.addons, "
        f"f'Failed to enable {ADDON_MODULE}: {{res}}'; "
        "bpy.ops.wm.save_userpref()"
    )
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        result = subprocess.run(
            [binary, "--background", "--python-exit-code", "1", "--python-expr", expr],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=45,
            creationflags=flags,
        )
    except subprocess.TimeoutExpired:
        _rollback_addon(target, copied, previous)
        msg = (
            "Blender timed out after 45s while enabling the MCP add-on. "
            "Close any open or hung Blender window and retry."
        )
        return {
            "ok": False,
            "module": ADDON_MODULE,
            "addonPath": str(target),
            "output": msg,
            "error": msg,
            "hint": (
                f"Close any open or hung Blender windows and retry, or install {ADDON_SOURCE} "
                "manually via Blender -> Edit -> Preferences -> Add-ons -> Install."
            ),
            "preflight": preflight(),
        }
    except (OSError, subprocess.SubprocessError) as exc:
        _rollback_addon(target, copied, previous)
        msg = f"Copied add-on, but failed to enable in Blender: {exc}"
        return {
            "ok": False,
            "module": ADDON_MODULE,
            "addonPath": str(target),
            "output": msg,
            "error": msg,
            "hint": (
                f"Check permissions for {addons_dir}, or install {ADDON_SOURCE} "
                "manually via Blender -> Edit -> Preferences -> Add-ons -> Install."
            ),
            "preflight": preflight(),
        }

    ok = result.returncode == 0
    output = _combine_output(result.stdout, result.stderr)
    if ok:
        error = ""
        hint = ""
        if not output:
            output = f"Installed and enabled {ADDON_MODULE}."
    else:
        _rollback_addon(target, copied, previous)
        error = _summarize_install_error(result.stdout, result.stderr, result.returncode)
        hint = (
            f"Check permissions for {addons_dir}, or install {ADDON_SOURCE} "
            "manually via Blender -> Edit -> Preferences -> Add-ons -> Install."
        )
        if not output:
            output = error
    return {
        "ok": ok,
        "module": ADDON_MODULE,
        "addonPath": str(target),
        "output": output,
        "error": error,
        "hint": hint,
        "preflight": preflight(),
    }


def ensure_mcp_addon_installed(blender_binary: str | None = None) -> dict[str, Any]:
    """Idempotently install and enable the MCP add-on only when not already present."""
    info = detect_mcp_addon(blender_binary=blender_binary)
    if info["installed"]:
        return {
            "ok": True,
            "alreadyInstalled": True,
            "module": info["module"],
            "addonPath": info["addonPath"],
            "output": f"{info['module']} is already installed.",
            "error": "",
            "hint": "",
            "preflight": preflight(),
        }
    result = install_mcp_addon(blender_binary=blender_binary)
    result["alreadyInstalled"] = False
    return result


def launch_blender_installer(method: str = "auto") -> dict[str, Any]:
    """Launch Blender's OS package-manager install command or open the official download page."""
    pm = detect_package_manager()
    if method != "download" and pm["available"]:
        cmd_text = " ".join(pm["command"])
        if os.name == "nt":
            try:
                subprocess.Popen(
                    ["cmd", "/k", cmd_text],
                    creationflags=subprocess.CREATE_NEW_CONSOLE,
                )
            except OSError:
                return {
                    "ok": False,
                    "launched": False,
                    "method": pm["id"],
                    "command": cmd_text,
                    "downloadUrl": DOWNLOAD,
                    "preflight": preflight(),
                }
            return {
                "ok": True,
                "launched": True,
                "method": pm["id"],
                "command": cmd_text,
                "downloadUrl": DOWNLOAD,
                "preflight": preflight(),
            }
        # On macOS/Linux return the command so the user can review and run it (e.g. sudo).
        return {
            "ok": True,
            "launched": False,
            "method": pm["id"],
            "command": cmd_text,
            "downloadUrl": DOWNLOAD,
            "preflight": preflight(),
        }

    try:
        webbrowser.open(DOWNLOAD)
    except OSError:
        pass
    return {
        "ok": True,
        "launched": True,
        "method": "download",
        "downloadUrl": DOWNLOAD,
        "command": "",
        "preflight": preflight(),
    }


def format_preflight_lines(report: dict[str, Any]) -> list[str]:
    """Format a preflight snapshot as crisp terminal status lines."""
    py_info = report["python"]
    pkg_info = report["packages"]
    bl_info = report["blender"]
    mcp_info = report["mcpAddon"]
    gpu_info = report["gpu"]

    lines = []
    if py_info["ok"]:
        lines.append(f"[OK] Python {py_info['version']}")
    else:
        lines.append(
            f"[MISSING] Python {py_info['version']} (requires 3.10+ — https://www.python.org/downloads/)"
        )

    if pkg_info["ok"]:
        names = ", ".join(item["packageName"] for item in pkg_info["items"])
        lines.append(f"[OK] Python packages: {names}")
    else:
        lines.append(f"[MISSING] Python packages: {', '.join(pkg_info['missing'])}")

    if bl_info["ok"]:
        ver = f" {bl_info['version']}" if bl_info["version"] else ""
        lines.append(f"[OK] Blender{ver} ({bl_info['path']})")
    else:
        lines.append(f"[MISSING] Blender not found — {bl_info['downloadUrl']}")

    if mcp_info["installed"]:
        lines.append(f"[OK] MCP add-on: {mcp_info['module']} ({mcp_info['addonPath']})")
    else:
        lines.append("[MISSING] MCP add-on not installed")

    if mcp_info["connected"]:
        lines.append(f"[OK] Live MCP connected at {mcp_info['host']}:{mcp_info['port']}")
    else:
        lines.append(
            f"[OPTIONAL] Live MCP not connected at {mcp_info['host']}:{mcp_info['port']} "
            "(open Blender with the add-on to render)"
        )

    if gpu_info["hasGpu"]:
        vram = f" ({gpu_info['vram']})" if gpu_info["vram"] else ""
        lines.append(f"[OPTIONAL] GPU: {gpu_info['name']}{vram}")
    else:
        lines.append("[OPTIONAL] GPU: not detected (CPU fallback)")

    if gpu_info["ollamaAvailable"]:
        lines.append(f"[OPTIONAL] Ollama: {gpu_info['ollamaPath']}")
    else:
        lines.append("[OPTIONAL] Ollama: not installed")

    return lines


def _prompt_yes_no(prompt: str) -> bool:
    """Ask a ``[y/N]`` question on stdin, treating EOF or interrupt as No."""
    try:
        answer = input(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer in ("y", "yes")


def run_cli_setup(
    check_only: bool = False,
    as_json: bool = False,
    non_interactive: bool = False,
    auto_mcp: bool = False,
) -> int:
    """Run CLI preflight reporting and optional automatic or interactive setup steps."""
    report = preflight()
    if (
        auto_mcp
        and report["blender"]["ok"]
        and not report["mcpAddon"]["installed"]
        and ADDON_SOURCE.is_file()
    ):
        install_result = install_mcp_addon()
        report = preflight()
        if not as_json:
            if install_result["ok"]:
                print(
                    f"[OK] Auto-installed MCP add-on: {install_result['module']} ({install_result['addonPath']})",
                    flush=True,
                )
            else:
                print(
                    f"[ERROR] MCP add-on auto-install failed: {install_result['error']} — {install_result['hint']}",
                    flush=True,
                )

    if as_json:
        print(json.dumps(report, indent=2), flush=True)
        # Always return 0 in --check mode so launchers proceed cleanly to the app.
        return 0 if (check_only or report["summary"]["coreReady"]) else 1

    for line in format_preflight_lines(report):
        print(line, flush=True)

    summary = report["summary"]
    if summary["coreReady"] or check_only or non_interactive or not sys.stdin.isatty():
        return 0

    missing_steps = summary["missingSteps"]
    if "python" in missing_steps:
        print("Please upgrade to Python 3.10+ manually: https://www.python.org/downloads/", flush=True)

    if "packages" in missing_steps:
        missing_pkgs = ", ".join(report["packages"]["missing"])
        if _prompt_yes_no(f"Install missing Python packages ({missing_pkgs})? [y/N]: "):
            result = install_python_packages()
            print(result["output"], flush=True)

    if "blender" in missing_steps:
        pm = report["blender"]["packageManager"]
        label = pm["label"] if pm["available"] else "browser download"
        if _prompt_yes_no(f"Launch Blender installer ({label})? [y/N]: "):
            result = launch_blender_installer()
            if result.get("command") and not result.get("launched"):
                print(f"Run in your terminal: {result['command']}", flush=True)
            elif result.get("method") == "download":
                print(f"Opened {result['downloadUrl']}", flush=True)
            else:
                print(f"Started {result['command']}", flush=True)

    if "mcp_addon" in missing_steps and blender():
        if _prompt_yes_no(f"Install and enable {ADDON_MODULE} in Blender? [y/N]: "):
            result = install_mcp_addon()
            print(result["output"], flush=True)

    return 0
