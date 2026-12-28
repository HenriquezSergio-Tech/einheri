"""The per-port runtime file that lets ``ein ui`` reach a running ``ein serve``.

``ein serve`` writes ``serve-<port>.json`` (mode 0600, in a 0700 directory) holding its
pid and a random secret. ``ein ui`` reads it and presents the secret as a bearer token to
``POST /ui/api/login-token``. The file is removed when the server stops.
"""

from __future__ import annotations

import errno
import json
import os
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from einheri.paths import default_paths


class RuntimeFileError(RuntimeError):
    pass


def runtime_dir(env: Mapping[str, str] | None = None) -> Path:
    values = env if env is not None else os.environ
    base = values.get("XDG_RUNTIME_DIR")
    if base and Path(base).is_dir():
        return Path(base) / "einheri"
    return default_paths(values).data_dir / "run"


def runtime_file(port: int, env: Mapping[str, str] | None = None) -> Path:
    return runtime_dir(env) / f"serve-{port}.json"


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def write_runtime_file(
    port: int,
    secret: str,
    *,
    pid: int | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Create the runtime file, replacing a stale one left by a dead process.

    Raises RuntimeFileError when a live process already owns the file for this port.
    """
    owner_pid = os.getpid() if pid is None else pid
    directory = runtime_dir(env)
    _private_dir(directory)
    path = directory / f"serve-{port}.json"
    existing = _read_existing(path)
    if existing is not None:
        other = existing.get("pid")
        if isinstance(other, int) and other != owner_pid and pid_alive(other):
            raise RuntimeFileError(
                f"another Einheri server (pid {other}) is registered for port {port} "
                f"in {path}; stop it or choose another port. "
                "If no Einheri server is running, delete this file."
            )
    if existing is not None or path.is_symlink():
        # Stale (dead pid, unreadable or a link): unlink removes the entry itself, never
        # a link target.
        path.unlink(missing_ok=True)
    payload = json.dumps({"pid": owner_pid, "port": port, "secret": secret}).encode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    return path


def read_runtime_file(port: int, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    path = runtime_file(port, env)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError as exc:
        raise RuntimeFileError(
            f"no running Einheri server found for port {port} ({path} does not exist); "
            "start one with `ein serve`"
        ) from exc
    except OSError as exc:
        raise RuntimeFileError(f"cannot open {path}: {exc.strerror}") from exc
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise RuntimeFileError(f"{path} must be owned by you and have mode 0600")
        data = json.loads(os.read(fd, 65536).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise RuntimeFileError(f"{path} is not a valid runtime file") from exc
    finally:
        os.close(fd)
    if not isinstance(data, dict) or not isinstance(data.get("secret"), str):
        raise RuntimeFileError(f"{path} is not a valid runtime file")
    return data


def remove_runtime_file(path: Path, *, pid: int | None = None) -> None:
    """Remove the runtime file if it still belongs to this process."""
    existing = _read_existing(path)
    owner = os.getpid() if pid is None else pid
    if existing is not None and existing.get("pid") == owner:
        path.unlink(missing_ok=True)


def _private_dir(directory: Path) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise RuntimeFileError(f"{directory} must be a directory, not a link")
    if info.st_uid != os.getuid():
        raise RuntimeFileError(f"{directory} is not owned by the current user")
    if info.st_mode & 0o077:
        directory.chmod(0o700)


def _read_existing(path: Path) -> dict[str, Any] | None:
    """Return the parsed file, {} for an unreadable one, or None when absent."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return {}
        raise RuntimeFileError(f"cannot open {path}: {exc.strerror}") from exc
    try:
        data = json.loads(os.read(fd, 65536).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}
    finally:
        os.close(fd)
    return data if isinstance(data, dict) else {}
