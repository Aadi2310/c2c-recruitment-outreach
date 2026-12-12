"""Portable inter-process lock files used for CSV and Word operations."""
from __future__ import annotations
import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator
from config import PATHS

_held = threading.local()


def _alive(pid: int) -> bool:
    """Return whether a process ID appears to be running on this host."""
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (OSError, ValueError):
        return False


@contextmanager
def file_lock(name: str, timeout: float = 180.0, stale_after: float = 300.0) -> Iterator[None]:
    """Acquire a named exclusive lock file, reclaim stale locks, and always release it."""
    if name not in {"csv", "word"}:
        raise ValueError("lock name must be 'csv' or 'word'")
    held = getattr(_held, "names", set())
    if name in held:
        raise RuntimeError(f"nested acquisition of {name} lock")
    lock_path = (PATHS.scratch / ".word.lock") if name == "word" else (PATHS.recruiters.parent / ".csv.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(f"{os.getpid()} {datetime.now().timestamp()}\n")
                stream.flush()
                os.fsync(stream.fileno())
            break
        except FileExistsError:
            stale = False
            try:
                stat = lock_path.stat()
                content = lock_path.read_text(encoding="utf-8").split()
                pid = int(content[0]) if content else -1
                stale = time.time() - stat.st_mtime > stale_after or not _alive(pid)
            except (OSError, ValueError, IndexError):
                stale = False
            if stale:
                try:
                    lock_path.unlink()
                    continue
                except FileNotFoundError:
                    continue
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Timed out waiting for {name} lock")
            time.sleep(0.25)
    current = set(getattr(_held, "names", set()))
    current.add(name)
    _held.names = current
    try:
        yield
    finally:
        current = set(getattr(_held, "names", set()))
        current.discard(name)
        _held.names = current
        try:
            lock_path.unlink()
        except FileNotFoundError:
            pass
