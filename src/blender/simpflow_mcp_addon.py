"""Loopback-only Blender MCP TCP bridge add-on compatible with simpFlow."""

bl_info = {
    "name": "simpFlow Blender MCP Bridge",
    "author": "simpFlow",
    "version": (1, 0, 0),
    "blender": (3, 0, 0),
    "category": "System",
    "description": "Loopback-only TCP bridge compatible with simpFlow and blender-mcp",
}

import contextlib
import io
import itertools
import json
import os
import queue
import socket
import threading

import bpy

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9876
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}
MAX_REQUEST_BYTES = 2 * 1024 * 1024  # 2 MiB hard cap per incoming request.
TIMER_INTERVAL = 0.05
REQUEST_TIMEOUT = 15.0
SOCKET_TIMEOUT = 1.0
MAX_SCENE_OBJECTS = 200


class _BridgeState:
    """Process-local server socket, worker thread, and main-thread dispatch queue."""

    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        self.stop_event = threading.Event()
        self.host = DEFAULT_HOST
        self.port = DEFAULT_PORT
        self.server_socket = None
        self.accept_thread = None
        self.requests = queue.Queue()


_state = _BridgeState()


def _resolve_bind_address():
    """Read host and port from env vars, constraining host strictly to loopback."""
    raw_host = (os.environ.get("BLENDER_MCP_HOST") or DEFAULT_HOST).strip()
    host = raw_host if raw_host in ALLOWED_HOSTS else DEFAULT_HOST
    raw_port = (os.environ.get("BLENDER_MCP_PORT") or "").strip()
    try:
        port = int(raw_port) if raw_port else DEFAULT_PORT
    except ValueError:
        port = DEFAULT_PORT
    if not (1 <= port <= 65535):
        port = DEFAULT_PORT
    return host, port


def _send_json(conn, payload):
    """Serialize one JSON response line to a client socket, ignoring disconnects."""
    encoded = (json.dumps(payload) + "\n").encode("utf-8")
    conn.sendall(encoded)


def _dispatch(request):
    """Execute one validated MCP request on Blender's main thread."""
    if not isinstance(request, dict):
        return {"status": "error", "message": "Request must be a JSON object"}
    cmd = request.get("type")
    params = request.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return {"status": "error", "message": "Parameter 'params' must be an object"}

    if cmd == "get_scene_info":
        scene = bpy.context.scene
        if scene is None:
            return {"status": "error", "message": "No active Blender scene"}
        objs = [
            {"name": obj.name, "type": obj.type}
            for obj in itertools.islice(scene.objects, MAX_SCENE_OBJECTS)
        ]
        return {
            "status": "success",
            "result": {
                "name": scene.name,
                "blenderVersion": bpy.app.version_string,
                "activeCamera": scene.camera.name if scene.camera else None,
                "objectCount": len(scene.objects),
                "objects": objs,
                "resolution": [scene.render.resolution_x, scene.render.resolution_y],
                "engine": scene.render.engine,
                "host": _state.host,
                "port": _state.port,
            },
        }

    if cmd == "execute_code":
        code = params.get("code")
        if not isinstance(code, str):
            return {"status": "error", "message": "Parameter 'code' must be a string"}
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                exec(code, {"bpy": bpy, "__builtins__": __builtins__})
        except Exception as exc:
            return {"status": "error", "message": f"{type(exc).__name__}: {exc}"}
        return {
            "status": "success",
            "result": {
                "stdout": buf.getvalue(),
                "executed": True,
            },
        }

    return {"status": "error", "message": f"Unknown command: {cmd}"}


def _process_queue():
    """Drain queued MCP commands safely on Blender's main thread."""
    if not _state.running:
        return None
    while True:
        try:
            entry = _state.requests.get_nowait()
        except queue.Empty:
            break
        if entry["cancelled"]:
            continue
        try:
            entry["result"].append(_dispatch(entry["request"]))
        except Exception as exc:
            entry["result"].append({"status": "error", "message": str(exc)})
        finally:
            entry["event"].set()
    return TIMER_INTERVAL if _state.running else None


def _execute_on_main_thread(request, stop_event):
    """Queue a request for the timer callback and block until it responds or times out."""
    event = threading.Event()
    entry = {"request": request, "event": event, "result": [], "cancelled": False}
    with _state.lock:
        if not _state.running or stop_event.is_set():
            return {"status": "error", "message": "Server stopped before executing request"}
        _state.requests.put(entry)
    if not event.wait(timeout=REQUEST_TIMEOUT):
        entry["cancelled"] = True
        return {"status": "error", "message": "Timed out waiting for Blender main thread"}
    if not entry["result"]:
        return {"status": "error", "message": "Server stopped before executing request"}
    return entry["result"][0]


def _extract_request(buffer):
    """Pop one newline-delimited or complete raw JSON object from buffer, if ready."""
    newline = buffer.find(b"\n")
    if newline != -1:
        raw = bytes(buffer[:newline]).strip()
        del buffer[:newline + 1]
        if not raw:
            return False, None, None
        try:
            return True, json.loads(raw.decode("utf-8")), None
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return True, None, f"Invalid JSON request: {exc}"

    # Support clients that send raw JSON without a trailing newline on a keep-open socket.
    stripped = bytes(buffer).lstrip()
    if not stripped:
        return False, None, None
    try:
        text = stripped.decode("utf-8")
        obj, end_idx = json.JSONDecoder().raw_decode(text)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False, None, None
    consumed = (len(buffer) - len(stripped)) + len(text[:end_idx].encode("utf-8"))
    del buffer[:consumed]
    return True, obj, None


def _handle_client(conn, stop_event):
    """Read newline-delimited or raw JSON requests from one socket until closed."""
    conn.settimeout(SOCKET_TIMEOUT)
    buffer = bytearray()
    try:
        while not stop_event.is_set():
            try:
                chunk = conn.recv(65536)
            except socket.timeout:
                continue
            if not chunk:
                break
            buffer.extend(chunk)
            if len(buffer) > MAX_REQUEST_BYTES:
                _send_json(conn, {"status": "error", "message": "Request exceeds 2 MiB limit"})
                return
            while True:
                ready, request, err = _extract_request(buffer)
                if not ready:
                    break
                if err:
                    _send_json(conn, {"status": "error", "message": err})
                else:
                    _send_json(conn, _execute_on_main_thread(request, stop_event))
        # Flush one trailing raw payload if the client closed its write half after sending.
        tail = bytes(buffer).strip()
        if tail and not stop_event.is_set():
            try:
                request = json.loads(tail.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                _send_json(conn, {"status": "error", "message": f"Invalid JSON request: {exc}"})
            else:
                _send_json(conn, _execute_on_main_thread(request, stop_event))
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass
    finally:
        with contextlib.suppress(OSError):
            conn.close()


def _accept_loop(server_sock, stop_event):
    """Accept incoming loopback TCP clients and hand each to a daemon worker thread."""
    server_sock.settimeout(SOCKET_TIMEOUT)
    while not stop_event.is_set():
        try:
            conn, _ = server_sock.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        worker = threading.Thread(target=_handle_client, args=(conn, stop_event), daemon=True)
        worker.start()


def _start_server():
    """Bind the loopback TCP listener, register the timer, and start accepting clients."""
    with _state.lock:
        if _state.running:
            return False, f"simpFlow MCP server already running on {_state.host}:{_state.port}"

        host, port = _resolve_bind_address()
        family = socket.AF_INET6 if host == "::1" else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        # Skip SO_REUSEADDR on Windows so a second listener fails loudly instead of double-binding.
        if os.name != "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
            sock.listen(8)
        except OSError as exc:
            sock.close()
            raise exc

        stop_event = threading.Event()
        _state.host = host
        _state.port = port
        _state.server_socket = sock
        _state.stop_event = stop_event
        _state.running = True
        if not bpy.app.timers.is_registered(_process_queue):
            bpy.app.timers.register(_process_queue, first_interval=TIMER_INTERVAL, persistent=True)
        thread = threading.Thread(target=_accept_loop, args=(sock, stop_event), daemon=True)
        _state.accept_thread = thread
        thread.start()
        return True, f"simpFlow MCP server listening on {host}:{port}"


def _stop_server():
    """Stop the TCP listener, unblock pending workers, and unregister the dispatch timer."""
    with _state.lock:
        sock = _state.server_socket
        thread = _state.accept_thread
        _state.running = False
        _state.stop_event.set()
        _state.server_socket = None
        _state.accept_thread = None

    if sock is not None:
        with contextlib.suppress(OSError):
            sock.close()
    if thread is not None and thread.is_alive():
        thread.join(timeout=1.5)

    # Unblock any worker waiting on main-thread dispatch during shutdown.
    while True:
        try:
            entry = _state.requests.get_nowait()
        except queue.Empty:
            break
        entry["result"].append({"status": "error", "message": "Server stopped"})
        entry["event"].set()

    if bpy.app.timers.is_registered(_process_queue):
        with contextlib.suppress(ValueError):
            bpy.app.timers.unregister(_process_queue)


class SIMPFLOW_OT_start_server(bpy.types.Operator):
    """Start the loopback-only simpFlow Blender MCP TCP bridge."""

    bl_idname = "blendermcp.start_server"
    bl_label = "Start MCP Server"
    bl_description = "Start the loopback-only simpFlow Blender MCP TCP bridge"

    def execute(self, context):
        try:
            started, message = _start_server()
        except OSError as exc:
            self.report({"WARNING"}, f"Could not start simpFlow MCP server: {exc}")
            return {"CANCELLED"}
        self.report({"INFO"}, message)
        return {"FINISHED"} if started or _state.running else {"CANCELLED"}


class SIMPFLOW_OT_stop_server(bpy.types.Operator):
    """Stop the simpFlow Blender MCP TCP bridge."""

    bl_idname = "blendermcp.stop_server"
    bl_label = "Stop MCP Server"
    bl_description = "Stop the simpFlow Blender MCP TCP bridge"

    def execute(self, context):
        _stop_server()
        self.report({"INFO"}, "simpFlow MCP server stopped")
        return {"FINISHED"}


class VIEW3D_PT_simpflow_mcp(bpy.types.Panel):
    """3D View sidebar panel displaying bridge status and start/stop controls."""

    bl_label = "simpFlow MCP"
    bl_idname = "VIEW3D_PT_simpflow_mcp"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "simpFlow MCP"

    def draw(self, context):
        layout = self.layout
        if _state.running:
            layout.label(text="Status: Running", icon="PLAY")
            layout.label(text=f"{_state.host}:{_state.port}")
            layout.operator("blendermcp.stop_server", text="Stop Server", icon="PAUSE")
        else:
            host, port = _resolve_bind_address()
            layout.label(text="Status: Stopped", icon="PAUSE")
            layout.label(text=f"{host}:{port}")
            layout.operator("blendermcp.start_server", text="Start Server", icon="PLAY")


_CLASSES = (
    SIMPFLOW_OT_start_server,
    SIMPFLOW_OT_stop_server,
    VIEW3D_PT_simpflow_mcp,
)


def register():
    """Register the MCP bridge operators and sidebar panel."""
    for cls in _CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    """Stop the server, remove the timer, and unregister all bridge classes."""
    _stop_server()
    for cls in reversed(_CLASSES):
        with contextlib.suppress(RuntimeError):
            bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
