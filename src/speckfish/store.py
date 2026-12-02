"""Reading and writing the small JSON files speckfish keeps (state, config, results).

Three things the plain `read_text` / `write_text` pairs did not give:

- `write_json_atomic`: a Ctrl+C or a crash in the middle of a write leaves the old file, never a
  truncated one that every later command trips over.
- `file_lock`: two speckfish processes on the same run (two CI jobs on one checkout) no longer lose each
  other's `state.json` entries by reading, modifying and writing at the same time.
- `read_json_cached`: `status` / `next` / `go` read the same `state.json` files many times per feature;
  the parsed copy is reused until the file's size or mtime changes.
"""
from __future__ import annotations

import contextlib
import json
import os
import stat
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

_CACHE: dict[str, tuple[tuple[int, int, int], Any]] = {}
_UMASK = os.umask(0)
os.umask(_UMASK)                                  # read it once without changing the caller's later writes
_DEFAULT_FILE_MODE = 0o666 & ~_UMASK


def _private(path: Path) -> bool:
    return ".speckfish" in path.parts


def secure_dir(path: Path) -> Path:
    """Create a directory below `.speckfish` as `0700` on POSIX; Windows uses its owner ACL."""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "nt" or ".speckfish" not in path.parts:
        return path
    for candidate in (path, *path.parents):
        with contextlib.suppress(OSError):
            os.chmod(candidate, 0o700)
        if candidate.name == ".speckfish":
            break
    return path


def secure_file(path: Path) -> Path:
    """Narrow a speckfish-owned file to `0600` on POSIX; Windows keeps its owner ACL."""
    path = Path(path)
    if os.name != "nt" and path.exists():
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)
    return path


def secure_open(path: Path, mode: str = "w") -> Any:
    """Open a speckfish-owned file with `O_EXCL` and mode `0600` before any content is written."""
    path = Path(path)
    secure_dir(path.parent)
    if path.exists():
        path.unlink()
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    return os.fdopen(fd, mode, encoding="utf-8")


def _atomic(path: Path, data: str | bytes, *, private: bool | None, encoding: str | None) -> None:
    path = Path(path)
    is_private = _private(path) if private is None else private
    if is_private:
        secure_dir(path.parent)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data.encode(encoding or "utf-8") if isinstance(data, str) else data)
        if os.name != "nt":
            if is_private:
                mode = 0o600
            else:
                try:
                    mode = stat.S_IMODE(path.stat().st_mode)
                except OSError:
                    mode = _DEFAULT_FILE_MODE
            os.chmod(tmp, mode)
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                # Windows: a reader (an editor, an antivirus scan) has the target open for a moment
                if attempt == 4:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def write_json_atomic(path: Path, data: object, private: bool | None = None, **dumps: Any) -> None:
    """Write `data` as JSON so that readers see the old file or the new one, never half of it."""
    path = Path(path)
    dumps.setdefault("indent", 2)
    dumps.setdefault("ensure_ascii", False)
    _atomic(path, json.dumps(data, **dumps), private=private, encoding="utf-8")


def write_text_atomic(path: Path, text: str, private: bool | None = None) -> None:
    _atomic(Path(path), text, private=private, encoding="utf-8")


def write_bytes_atomic(path: Path, data: bytes, private: bool | None = None) -> None:
    """Like write_text_atomic, byte for byte: no newline translation (a CRLF file stays CRLF)."""
    _atomic(Path(path), data, private=private, encoding=None)


@contextlib.contextmanager
def file_lock(path: Path, timeout: float = 10.0, stale: float = 60.0) -> Iterator[bool]:
    """Exclusive lock around a read-modify-write of `path` (a `<path>.lock` file).

    Best effort by design: a lock older than `stale` seconds belongs to a dead process and is taken over,
    and after `timeout` the block runs anyway (yielding False) rather than hanging a pipeline.

    On Windows, creating the lock file while another process is deleting it fails with PermissionError, not
    FileExistsError: that is "busy, try again", never "nothing to protect" (treating it as the latter let
    two writers run unlocked and lose state entries).
    """
    lock = Path(str(path) + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    if not os.access(lock.parent, os.W_OK):
        yield False                          # read-only folder: nothing can be locked, do not wait the timeout out
        return
    deadline = time.time() + timeout
    held = False
    while True:
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            held = True
            break
        except (FileExistsError, PermissionError) as busy:
            if isinstance(busy, FileExistsError):
                try:
                    if time.time() - lock.stat().st_mtime > stale:
                        lock.unlink()
                        continue
                except OSError:
                    continue                 # it vanished between the two calls: try again
            if time.time() >= deadline:
                break
            time.sleep(0.02)
        except OSError:
            break                            # anything else (no such folder, read-only): nothing to protect
    try:
        yield held
    finally:
        if held:
            with contextlib.suppress(OSError):
                lock.unlink()


def read_json_retry(path: Path, attempts: int = 6) -> Any:
    """JSON of `path`, or None when it does not exist or is not valid JSON.

    A file being replaced can fail to open for a moment on Windows (PermissionError). That is retried, and if
    it persists the error is raised: reading it as "empty" would make the next write erase what was there.
    """
    for attempt in range(attempts):
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.05 * (attempt + 1))
        except (OSError, ValueError):
            return None
    return None


def read_json_cached(path: Path) -> Any:
    """Parsed JSON of `path`, or None when it is missing or unreadable.

    The returned object is shared: treat it as read-only (copy it before changing it).
    """
    key = str(path)
    try:
        st = os.stat(key)
    except OSError:
        _CACHE.pop(key, None)
        return None
    sig = (st.st_size, st.st_mtime_ns, st.st_ino)     # an atomic replace is a new inode
    hit = _CACHE.get(key)
    if hit is not None and hit[0] == sig:
        return hit[1]
    try:
        data = json.loads(Path(key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if len(_CACHE) > 4096:
        _CACHE.clear()
    _CACHE[key] = (sig, data)
    return data
