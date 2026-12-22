"""Live Blender MCP client supporting both TCP addon sockets and stdio servers.

Protocol A (TCP addon socket, default ``127.0.0.1:9876``):
    Matches ``ahujasid/blender-mcp``'s ``addon.py`` protocol. Requests are UTF-8
    JSON objects ``{"type": "<cmd>", "params": {...}}`` and responses are JSON
    objects containing ``status`` (``"success"`` or ``"error"``) and payload data.

Protocol B (external stdio MCP server):
    Spawns a configured command (for example ``uvx blender-mcp``) and exchanges
    newline-delimited JSON-RPC 2.0 messages (``initialize``,
    ``notifications/initialized``, and ``tools/list``) with strict deadline and
    process cleanup so child processes never leak.
"""

from __future__ import annotations

import json
import os
import queue
import shlex
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9876
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
RECV_CHUNK_SIZE = 65536
STDERR_CAPTURE_LIMIT = 4096
BUILTIN_ADDON_TOOLS = ("get_scene_info", "execute_code")
MCP_PROTOCOL_VERSION = "2024-11-05"


def _parse_port(value: Any) -> int:
    """Validate and return a TCP port number in ``1..65535``."""
    if value is None or value == "":
        return DEFAULT_PORT
    if isinstance(value, bool):
        raise RuntimeError(f"Invalid TCP port: {value!r}")
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"Invalid TCP port: {value!r}") from exc
    if not (1 <= port <= 65535):
        raise RuntimeError(f"TCP port out of range (1-65535): {port}")
    return port


def _resolve_host_port(config: dict[str, Any] | None) -> tuple[str, int]:
    """Extract and validate ``mcpHost`` and ``mcpPort`` from a config mapping."""
    cfg = config or {}
    raw_host = cfg.get("mcpHost")
    host = str(raw_host).strip() if raw_host is not None else ""
    if not host:
        host = DEFAULT_HOST
    port = _parse_port(cfg.get("mcpPort"))
    return host, port


def _extract_error_message(payload: dict[str, Any]) -> str:
    """Pull a readable error message from an addon or JSON-RPC error object."""
    for key in ("message", "error", "result"):
        value = payload.get(key)
        if value:
            return value if isinstance(value, str) else json.dumps(value)
    return "unknown error"


def send_addon_command(
    host: str,
    port: int | str,
    command_type: str,
    params: dict[str, Any] | None = None,
    timeout: float = 4.0,
) -> dict[str, Any]:
    """Send a command to the Blender MCP TCP addon socket and return parsed JSON.

    Reads chunks up to 2 MiB until a complete JSON value parses (breaking
    immediately so sockets kept open by the addon do not stall until EOF), or
    until EOF/timeout. Raises ``RuntimeError`` on transport errors, timeouts,
    malformed JSON, or responses where ``status == "error"``.
    """
    target_host = str(host or "").strip() or DEFAULT_HOST
    port_num = _parse_port(port)
    cmd = str(command_type or "").strip()
    if not cmd:
        raise RuntimeError("Blender addon command_type must not be empty")

    payload_bytes = (
        json.dumps({"type": cmd, "params": params if params is not None else {}}) + "\n"
    ).encode("utf-8")
    deadline = time.monotonic() + max(float(timeout), 0.1)
    buffer = bytearray()

    try:
        with socket.create_connection((target_host, port_num), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(payload_bytes)

            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"Timed out after {float(timeout):.1f}s waiting for response"
                    )
                sock.settimeout(remaining)

                chunk = sock.recv(RECV_CHUNK_SIZE)
                if not chunk:
                    break
                buffer.extend(chunk)
                if len(buffer) > MAX_RESPONSE_BYTES:
                    raise RuntimeError(
                        f"Blender addon response exceeded {MAX_RESPONSE_BYTES} bytes"
                    )

                # Break immediately once valid JSON arrives because addon.py may
                # keep the TCP connection open after writing a complete reply.
                try:
                    text = buffer.decode("utf-8")
                    if text.strip():
                        json.loads(text)
                        break
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
    except TimeoutError as exc:
        raise RuntimeError(
            f"Blender addon at {target_host}:{port_num} timed out for '{cmd}': {exc}"
        ) from exc
    except OSError as exc:
        raise RuntimeError(
            f"Could not reach Blender addon at {target_host}:{port_num}: {exc}"
        ) from exc

    if not buffer.strip():
        raise RuntimeError(
            f"Blender addon at {target_host}:{port_num} returned an empty response"
        )

    try:
        parsed = json.loads(buffer.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            f"Blender addon at {target_host}:{port_num} returned malformed JSON: {exc}"
        ) from exc

    if not isinstance(parsed, dict):
        raise RuntimeError(
            f"Blender addon at {target_host}:{port_num} returned unexpected payload type "
            f"({type(parsed).__name__})"
        )

    if parsed.get("status") == "error":
        raise RuntimeError(
            f"Blender addon error for '{cmd}': {_extract_error_message(parsed)}"
        )

    return parsed


def _resolve_command(command: str) -> tuple[str | None, str]:
    """Strip quotes/whitespace and resolve an executable path safely."""
    cleaned = str(command or "").strip().strip('"').strip("'").strip()
    if not cleaned:
        return None, "No MCP command configured"

    # Avoid .resolve() on direct file paths so venv launcher shims keep their
    # neighboring pyvenv.cfg lookup intact.
    try:
        candidate = Path(cleaned)
        if candidate.is_file():
            return str(candidate), ""
    except OSError:
        pass

    found = shutil.which(cleaned)
    if found:
        return found, ""

    return None, f"Command '{command}' not found"


def _split_args(args_str: str) -> list[str]:
    """Split CLI arguments while preserving Windows backslashes in paths."""
    raw = str(args_str or "").strip()
    if not raw:
        return []
    posix = os.name != "nt"
    tokens = shlex.split(raw, posix=posix)
    if posix:
        return tokens
    cleaned: list[str] = []
    for token in tokens:
        if len(token) >= 2 and token[0] == token[-1] and token[0] in ('"', "'"):
            cleaned.append(token[1:-1])
        else:
            cleaned.append(token)
    return cleaned


def _pump_stdout(stream: Any, out_queue: queue.Queue[str | None]) -> None:
    """Read newline-delimited stdout lines on a daemon thread for deadline control."""
    try:
        for line in stream:
            out_queue.put(line)
    except (OSError, ValueError):
        pass
    finally:
        out_queue.put(None)


def _pump_stderr(stream: Any, chunks: list[str]) -> None:
    """Drain stderr continuously so the child never blocks on a full pipe buffer."""
    captured = 0
    try:
        for line in stream:
            if captured < STDERR_CAPTURE_LIMIT:
                remaining = STDERR_CAPTURE_LIMIT - captured
                piece = line[:remaining]
                chunks.append(piece)
                captured += len(piece)
    except (OSError, ValueError):
        pass


def _write_jsonrpc(proc: subprocess.Popen[str], message: dict[str, Any]) -> None:
    """Serialize and flush one newline-delimited JSON-RPC 2.0 message."""
    assert proc.stdin is not None
    proc.stdin.write(json.dumps(message) + "\n")
    proc.stdin.flush()


def _wait_for_jsonrpc_id(
    out_queue: queue.Queue[str | None],
    expected_id: int,
    deadline: float,
) -> tuple[dict[str, Any] | None, str]:
    """Read queued stdout lines until a JSON-RPC response matching ``expected_id`` arrives."""
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None, "timeout"
        try:
            line = out_queue.get(timeout=remaining)
        except queue.Empty:
            return None, "timeout"
        if line is None:
            return None, "eof"
        stripped = line.strip()
        if not stripped:
            continue
        try:
            msg = json.loads(stripped)
        except json.JSONDecodeError:
            # Ignore non-JSON startup banners or log lines emitted on stdout.
            continue
        if isinstance(msg, dict) and msg.get("id") == expected_id:
            return msg, ""


def _terminate_process(
    proc: subprocess.Popen[str],
    stdout_thread: threading.Thread | None,
    stderr_thread: threading.Thread | None,
) -> None:
    """Shut down the stdio MCP subprocess cleanly without leaking processes or hanging."""
    if proc.stdin is not None:
        try:
            proc.stdin.close()
        except (OSError, ValueError):
            pass

    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=1.5)
            except (OSError, subprocess.TimeoutExpired):
                pass
        except OSError:
            pass

    # Join reader threads before closing pipes so we never deadlock on a stream
    # lock held by a thread blocked on an inherited grandchild write handle.
    for thread, stream in ((stdout_thread, proc.stdout), (stderr_thread, proc.stderr)):
        if thread is not None:
            thread.join(timeout=0.5)
        if stream is not None and (thread is None or not thread.is_alive()):
            try:
                stream.close()
            except (OSError, ValueError):
                pass


def _format_stderr_suffix(stderr_chunks: list[str]) -> str:
    """Return a compact, single-line stderr hint when present."""
    text = " ".join("".join(stderr_chunks).split())
    if not text:
        return ""
    if len(text) > 300:
        text = text[:297] + "..."
    return f": {text}"


def list_stdio_tools(
    command: str,
    args_str: str = "",
    host: str = DEFAULT_HOST,
    port: int | str = DEFAULT_PORT,
    timeout: float = 8.0,
) -> tuple[list[str], str]:
    """Query an external stdio MCP server via JSON-RPC 2.0 and list its tool names.

    Returns ``(tool_names, "")`` on success or ``([], reason)`` on failure.
    Always terminates the spawned subprocess in a ``finally`` block.
    """
    resolved, err = _resolve_command(command)
    if not resolved:
        return [], err

    try:
        port_num = _parse_port(port)
    except RuntimeError as exc:
        return [], str(exc)

    try:
        args = _split_args(args_str)
    except ValueError as exc:
        return [], f"Invalid MCP args: {exc}"

    env = {
        **os.environ,
        "BLENDER_HOST": str(host),
        "BLENDER_PORT": str(port_num),
    }
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

    try:
        proc = subprocess.Popen(
            [resolved, *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            creationflags=creationflags,
        )
    except OSError as exc:
        return [], f"Failed to launch MCP server '{resolved}': {exc}"

    out_queue: queue.Queue[str | None] = queue.Queue()
    stderr_chunks: list[str] = []
    stdout_thread = threading.Thread(
        target=_pump_stdout, args=(proc.stdout, out_queue), daemon=True
    )
    stderr_thread = threading.Thread(
        target=_pump_stderr, args=(proc.stderr, stderr_chunks), daemon=True
    )
    stdout_thread.start()
    stderr_thread.start()

    deadline = time.monotonic() + max(float(timeout), 0.1)
    try:
        _write_jsonrpc(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "simpFlow", "version": "1.0.0"},
                },
            },
        )
        init_resp, status = _wait_for_jsonrpc_id(out_queue, 1, deadline)
        if init_resp is None:
            suffix = _format_stderr_suffix(stderr_chunks)
            if status == "timeout":
                return [], f"Timed out during MCP initialize after {float(timeout):.1f}s{suffix}"
            return [], f"MCP server exited during initialize{suffix}"
        if "error" in init_resp and init_resp["error"] is not None:
            err_obj = init_resp["error"]
            msg = err_obj.get("message", err_obj) if isinstance(err_obj, dict) else err_obj
            return [], f"MCP initialize error: {msg}"

        _write_jsonrpc(
            proc,
            {
                "jsonrpc": "2.0",
                "method": "notifications/initialized",
                "params": {},
            },
        )
        _write_jsonrpc(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/list",
                "params": {},
            },
        )
        tools_resp, status = _wait_for_jsonrpc_id(out_queue, 2, deadline)
        if tools_resp is None:
            suffix = _format_stderr_suffix(stderr_chunks)
            if status == "timeout":
                return [], f"Timed out during MCP tools/list after {float(timeout):.1f}s{suffix}"
            return [], f"MCP server exited before returning tools/list{suffix}"
        if "error" in tools_resp and tools_resp["error"] is not None:
            err_obj = tools_resp["error"]
            msg = err_obj.get("message", err_obj) if isinstance(err_obj, dict) else err_obj
            return [], f"MCP tools/list error: {msg}"

        result = tools_resp.get("result")
        raw_tools = result.get("tools", []) if isinstance(result, dict) else []
        tool_names = [
            str(tool["name"])
            for tool in raw_tools
            if isinstance(tool, dict) and tool.get("name")
        ]
        return tool_names, ""
    except (BrokenPipeError, OSError, ValueError) as exc:
        suffix = _format_stderr_suffix(stderr_chunks)
        return [], f"MCP stdio communication failed: {exc}{suffix}"
    finally:
        _terminate_process(proc, stdout_thread, stderr_thread)


def inspect_mcp(config: dict[str, Any] | None) -> dict[str, Any]:
    """Probe the Blender addon TCP socket and optional stdio MCP server.

    Returns a dictionary with ``connected``, ``host``, ``port``, ``sceneInfo``,
    ``tools``, and ``error`` keys.
    """
    cfg = config or {}
    raw_host = cfg.get("mcpHost")
    host = str(raw_host).strip() if raw_host is not None else ""
    if not host:
        host = DEFAULT_HOST

    connected = False
    scene_info: Any = None
    tools: list[str] = []
    errors: list[str] = []

    try:
        port = _parse_port(cfg.get("mcpPort"))
    except RuntimeError as exc:
        raw_port = cfg.get("mcpPort")
        return {
            "connected": False,
            "host": host,
            "port": raw_port if raw_port not in (None, "") else DEFAULT_PORT,
            "sceneInfo": None,
            "tools": [],
            "error": str(exc),
        }

    try:
        resp = send_addon_command(host, port, "get_scene_info", {}, timeout=2.5)
        connected = True
        scene_info = resp["result"] if "result" in resp else resp
        tools.extend(BUILTIN_ADDON_TOOLS)
    except RuntimeError as exc:
        errors.append(str(exc))

    mcp_command = str(cfg.get("mcpCommand") or "").strip()
    if mcp_command:
        mcp_args = str(cfg.get("mcpArgs") or "")
        stdio_tools, stdio_err = list_stdio_tools(
            mcp_command,
            mcp_args,
            host=host,
            port=port,
            timeout=8.0,
        )
        for name in stdio_tools:
            if name not in tools:
                tools.append(name)
        if stdio_err:
            errors.append(stdio_err)

    return {
        "connected": connected,
        "host": host,
        "port": port,
        "sceneInfo": scene_info,
        "tools": tools,
        "error": "; ".join(errors),
    }


def push_scene_to_blender(
    config: dict[str, Any] | None,
    blend_path: str | Path,
) -> dict[str, Any]:
    """Ask the running Blender instance (via addon TCP socket) to open ``blend_path``."""
    host, port = _resolve_host_port(config)
    resolved = Path(blend_path).resolve()
    code = (
        "import bpy\n"
        "bpy.ops.wm.open_mainfile(filepath=" + json.dumps(str(resolved)) + ")"
    )
    resp = send_addon_command(host, port, "execute_code", {"code": code}, timeout=6.0)
    return {
        "synced": True,
        "scene": str(resolved),
        "response": resp,
    }
