"""Blender startup hook that enables and auto-starts the Blender MCP server."""

import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
import time

import bpy

HERE = str(Path(__file__).resolve().parent)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

MCP_ADDON_MODULES = ("simpflow_mcp_addon", "blender_mcp", "addon")
STATUS_PATH = Path(HERE).parents[1] / ".studio" / "mcp_startup.json"


def _write_status(ok: bool, stage: str, message: str):
    """Atomically record startup progress for studio diagnostics without crashing Blender."""
    payload = {
        "ok": bool(ok),
        "stage": stage,
        "message": message,
        "updatedAt": time.time(),
    }
    tmp_name = None
    try:
        STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", dir=STATUS_PATH.parent, delete=False, encoding="utf-8", suffix=".tmp") as handle:
            tmp_name = handle.name
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.replace(tmp_name, STATUS_PATH)
        tmp_name = None
    except OSError:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _enable_mcp_addon():
    """Enable, install, or fallback-load the Blender MCP add-on."""
    addons = bpy.context.preferences.addons
    last_err = ""
    for name in MCP_ADDON_MODULES:
        if name in addons:
            print(f"[simpFlow] Blender MCP add-on already enabled: {name}")
            _write_status(True, "addon_enabled", f"Enabled {name}")
            return True
        try:
            bpy.ops.preferences.addon_enable(module=name)
            print(f"[simpFlow] Enabled Blender MCP add-on: {name}")
            _write_status(True, "addon_enabled", f"Enabled {name}")
            return True
        except Exception as exc:
            last_err = str(exc)
            print(f"[simpFlow] Could not enable add-on '{name}': {exc}")

    bundled = Path(HERE) / "simpflow_mcp_addon.py"
    if bundled.is_file():
        try:
            import addon_utils

            bpy.ops.preferences.addon_install(filepath=str(bundled), overwrite=True)
            addon_utils.modules_refresh()
            bpy.ops.preferences.addon_enable(module="simpflow_mcp_addon")
            try:
                bpy.ops.wm.save_userpref()
            except Exception as save_exc:
                # Read-only userpref must not block MCP activation for this session.
                print(f"[simpFlow] Could not save user preferences: {save_exc}")
            if "simpflow_mcp_addon" in bpy.context.preferences.addons:
                print("[simpFlow] Installed and enabled simpflow_mcp_addon")
                _write_status(True, "addon_installed", "Installed and enabled simpflow_mcp_addon")
                return True
            last_err = "simpflow_mcp_addon did not remain enabled after install"
        except Exception as exc:
            last_err = str(exc)
            print(f"[simpFlow] Permanent add-on install failed: {exc}")

        try:
            if HERE not in sys.path:
                sys.path.insert(0, HERE)
            import simpflow_mcp_addon

            # Guard against duplicate operator/panel registration in the same session.
            if not ("blendermcp" in dir(bpy.ops) and "start_server" in dir(bpy.ops.blendermcp)):
                simpflow_mcp_addon.register()
            msg = "Loaded bundled simpflow_mcp_addon in-memory (permanent install failed: " + last_err + ")"
            print(f"[simpFlow] {msg}")
            _write_status(True, "addon_fallback", msg)
            return True
        except Exception as exc:
            last_err = str(exc)
            print(f"[simpFlow] In-memory add-on fallback failed: {exc}")

    err_msg = last_err or "Blender MCP add-on not found"
    print("[simpFlow] Blender MCP add-on not found; enable it manually in Preferences to use MCP.")
    _write_status(False, "addon_enable", err_msg)
    return False


def _start_mcp_server():
    """One-shot timer callback to start the Blender MCP socket server."""
    try:
        # Check dir() because bpy.ops returns lazy proxies for unregistered operators.
        if "blendermcp" in dir(bpy.ops) and "start_server" in dir(bpy.ops.blendermcp):
            result = bpy.ops.blendermcp.start_server()
            print(f"[simpFlow] Blender MCP server start result: {result}")
            if "FINISHED" in result:
                _write_status(True, "running", "MCP bridge listening")
            else:
                _write_status(False, "start_server", f"blendermcp.start_server returned {result}")
        else:
            msg = "blendermcp.start_server operator unavailable"
            print(f"[simpFlow] {msg}; skipping auto-start.")
            _write_status(False, "start_server", msg)
    except Exception as exc:
        print(f"[simpFlow] Failed to start Blender MCP server: {exc}")
        _write_status(False, "start_server", str(exc))
    return None


def main():
    """Attempt add-on activation and defer MCP server startup until UI is ready."""
    _enable_mcp_addon()
    bpy.app.timers.register(_start_mcp_server, first_interval=1.0)
    print("[simpFlow] Scheduled Blender MCP auto-start in 1.0s.")


if __name__ == "__main__":
    main()
