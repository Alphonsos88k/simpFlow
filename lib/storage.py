"""Shared project paths and atomic JSON storage for simpFlow and the office."""
import json
import os
import time
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".studio"


def write_json(path, value):
    """Publish complete snapshots so the HUD never reads partial JSON."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = None
    try:
        with NamedTemporaryFile("w", encoding="utf8", dir=path.parent, delete=False, suffix=".tmp") as f:
            tmp_name = f.name
            json.dump(value, f, indent=2)
        for attempt in range(4):
            try:
                os.replace(tmp_name, path)
                tmp_name = None
                return
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.02)
    finally:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def read_json(path, default, strict=False):
    """Read optional state using the supplied first-launch default."""
    path = Path(path)
    for attempt in range(3):
        try:
            if not path.exists():
                return default
            return json.loads(path.read_text(encoding="utf8"))
        except PermissionError:
            if attempt == 2:
                if strict:
                    raise
                return default
            time.sleep(0.02)
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            return default
