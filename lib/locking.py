"""Small OS-managed file locks for shared local state."""
from contextlib import contextmanager
import os
from pathlib import Path
import time


@contextmanager
def exclusive(path, wait=0):
    """Lock one byte across processes. The OS releases it even after a crash."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait
    if os.name == "nt":
        import msvcrt
    else:
        import fcntl
    with path.open("a+b") as stream:
        while True:
            try:
                if os.name == "nt":
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as error:
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"Another process holds {path.stem}") from error
                time.sleep(.03)
        try:
            yield
        finally:
            # Unlock explicitly before closing so rapid consecutive acquires do not collide.
            try:
                if os.name == "nt":
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(stream, fcntl.LOCK_UN)
            except OSError:
                pass

