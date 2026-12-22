"""Command line and desktop entry point for simpFlow."""
import argparse
import json
import os
import signal
import subprocess
import sys
import time
import webbrowser
from urllib.request import urlopen

from lib.storage import ROOT, STATE
from lib.runtime import (DEBUG_ENV, DOWNLOAD, MCP_REQUIRED, blender, debug_enabled, render,
                         render_gate, settings, sync_live_blender)
from lib.setup import format_preflight_lines, preflight, run_cli_setup
from src.server import HOST, PORT, code_fingerprint, extension, serve

URL = f"http://{HOST}:{PORT}"
_DEBUG_COMMANDS = ("serve", "restart", "render")


def health():
    """Return parsed `/api/health` payload for this port, or None when unreachable."""
    try:
        with urlopen(URL + "/api/health", timeout=.4) as response:
            data = json.load(response)
            return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def running():
    """Reuse only a matching server from this checkout."""
    data = health()
    return bool(data and data.get("app") == "simpFlow" and data.get("root") == str(ROOT))


def stop_server():
    """Stop a running studio server belonging to this checkout and wait up to 3s."""
    data = health()
    if not data or data.get("app") != "simpFlow" or data.get("root") != str(ROOT):
        return False
    pid = data.get("pid")
    if type(pid) is not int or pid <= 0:
        return False
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=subprocess.CREATE_NO_WINDOW, check=False)
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return True
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if not running():
            return True
        time.sleep(.1)
    return not running()


def start_server(force_restart=False):
    """Start the shared studio in the background."""
    current = health() or {}
    stale = current.get("fingerprint") != code_fingerprint()
    # An explicit --debug/--no-debug restarts a server running in the other mode.
    wrong_mode = DEBUG_ENV in os.environ and current.get("debug") is not debug_enabled()
    if running() and (force_restart or stale or wrong_mode):
        stop_server()
    if not running():
        STATE.mkdir(parents=True, exist_ok=True)
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        with (STATE / "server.log").open("a", encoding="utf8") as log:
            child = subprocess.Popen([sys.executable, str(ROOT / "studio.py"), "serve"],
                                     stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                     creationflags=flags, start_new_session=os.name != "nt")
        for _ in range(40):
            if running():
                break
            if child.poll() is not None:
                raise SystemExit("Could not start server. Check .studio/server.log and port 8765.")
            time.sleep(.1)
        else:
            raise SystemExit("Studio startup timed out")
    print(URL + extension.home)


def add_debug_flags(parser, default):
    """Add hidden --debug/--no-debug switches; subcommands use SUPPRESS so they never clobber."""
    group = parser.add_mutually_exclusive_group()
    # Hidden from --help on purpose: debug is a developer switch (see docs/ARCHITECTURE.md).
    group.add_argument("--debug", dest="debug", action="store_const", const=True, default=default,
                       help=argparse.SUPPRESS)
    group.add_argument("--no-debug", dest="debug", action="store_const", const=False, default=default,
                       help=argparse.SUPPRESS)


def render_cli():
    """Render the saved preferences with the same MCP gate and live hand-off as the web app."""
    gate = render_gate()
    if not gate["allowed"]:
        raise SystemExit(MCP_REQUIRED["error"])
    folder = render(settings())
    print(folder)
    live = sync_live_blender(folder)
    if live["synced"] or live["error"]:
        print("Live Blender: " + ("scene opened" if live["synced"] else live["error"]))


def main():
    """Route CLI operations. With no arguments, open the local studio."""
    parser = argparse.ArgumentParser(description=__doc__)
    add_debug_flags(parser, None)
    commands = parser.add_subparsers(dest="command")
    for name in ("serve", "restart", "stop", "render", "doctor"):
        sub = commands.add_parser(name)
        if name in _DEBUG_COMMANDS:
            add_debug_flags(sub, argparse.SUPPRESS)
    extension.add_commands(commands, add_debug_flags)
    setup = commands.add_parser("setup")
    setup.add_argument("--check", action="store_true")
    setup.add_argument("--json", action="store_true")
    setup.add_argument("--non-interactive", action="store_true")
    setup.add_argument("--auto-mcp", action="store_true")
    args = parser.parse_args()
    if args.debug is not None:
        # The env var reaches the served process, including the detached daemon spawned below.
        os.environ[DEBUG_ENV] = "1" if args.debug else "0"
    if extension.run_command(args, start_server):
        return
    if args.command == "restart":
        return start_server(force_restart=True)
    if args.command == "stop":
        print("Stopped" if stop_server() else "Not running")
        return
    if args.command == "setup":
        raise SystemExit(run_cli_setup(check_only=args.check, as_json=args.json,
                                       non_interactive=args.non_interactive,
                                       auto_mcp=args.auto_mcp))
    if args.command == "doctor":
        for line in format_preflight_lines(preflight()):
            print(line, flush=True)
        return
    binary = blender()
    print(f"Blender: {binary}" if binary else "Blender missing. Download " + DOWNLOAD, flush=True)
    if args.command == "render":
        return render_cli()
    print(URL, flush=True)
    if args.command is None:
        start_server()
        webbrowser.open(URL)
        return
    try:
        serve()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

