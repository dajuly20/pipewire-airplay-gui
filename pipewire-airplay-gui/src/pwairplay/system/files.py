"""Dateien sicher schreiben und prüfen (ohne gi): atomar, mit fsync, Prüfsummen."""

from __future__ import annotations

import contextlib
import hashlib
import os
from pathlib import Path


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fsync_dir(directory: Path) -> None:
    """Ordnereintrag dauerhaft machen (nach os.replace/rename/unlink). Fehler werden ignoriert (z. B. tmpfs)."""
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        with contextlib.suppress(OSError):
            os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write_bytes(path: Path, data: bytes, *, mode: int = 0o644) -> None:
    """``data`` atomar nach ``path`` schreiben: tmp im selben Ordner, fsync, os.replace, Ordner-fsync.

    Ein Abbruch hinterlässt entweder die alte oder die neue Datei, nie eine halbe. Ist ``path`` ein Symlink,
    wird der Link ersetzt, nicht sein Ziel.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode & 0o7777)
    try:
        try:
            view = memoryview(data)
            while view:
                n = os.write(fd, view)
                view = view[n:]
            os.fchmod(fd, mode & 0o7777)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    fsync_dir(path.parent)


def atomic_symlink(path: Path, target: str) -> None:
    """Symlink ``path`` → ``target`` atomar anlegen bzw. ersetzen."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    with contextlib.suppress(FileNotFoundError):
        tmp.unlink()
    os.symlink(target, tmp)
    try:
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    fsync_dir(path.parent)


def remove_entry(path: Path) -> bool:
    """Datei oder Symlink entfernen (nie einem Link folgen, nie Ordner). True, wenn etwas entfernt wurde."""
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    fsync_dir(path.parent)
    return True
