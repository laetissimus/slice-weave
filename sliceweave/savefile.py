"""Exports are written to disk by this program, never handed to the browser as a download.

Browsers check downloads with an online service: Chrome's Safe Browsing sends Google the file's
name, size, checksum and address, and Edge has a similar check (SmartScreen). That happens in the
browser, outside the network guard of this process, also for files that come from 127.0.0.1, and
also when a page writes into a folder with the File System Access API. A file that this process
writes itself is never a browser download, so there is nothing to check or report.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

_lock = threading.Lock()

# folders of programs that upload what is saved in them
SYNC_NAMES = [(r"onedrive( - .*)?", "OneDrive"), (r"dropbox( \(.*\))?", "Dropbox"),
              (r"google ?drive|my drive|googledrive-.*", "Google Drive"), (r"box( sync)?|box-box", "Box"),
              (r"icloud ?drive|com~apple~clouddocs", "iCloud Drive"), (r"nextcloud", "Nextcloud")]


class SaveError(ValueError):
    pass


def default_folder() -> Path:
    """The user's Downloads folder (Windows: also when it was moved to another place)."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]
            # FOLDERID_Downloads {374DE290-123F-4565-9164-39C4925E467B}
            fid = GUID(0x374DE290, 0x123F, 0x4565, (ctypes.c_ubyte * 8)(0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B))
            fn = ctypes.windll.shell32.SHGetKnownFolderPath
            fn.argtypes = [ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
            fn.restype = ctypes.c_long
            free = ctypes.windll.ole32.CoTaskMemFree
            free.argtypes, free.restype = [ctypes.c_void_p], None
            out = ctypes.c_void_p()
            hr = fn(ctypes.byref(fid), 0, None, ctypes.byref(out))
            path = ctypes.wstring_at(out.value) if hr == 0 and out.value else ""
            free(out)
            if path:
                return Path(path)
        except (OSError, AttributeError, ValueError):
            pass
    return Path.home() / "Downloads"


def folder(setting: str) -> Path:
    return Path(setting) if setting else default_folder()


def check_folder(text: str) -> Path:
    """A folder typed or pasted by the user: a full path to an existing, writable folder."""
    t = (text or "").strip().strip('"').strip()
    if not t:
        raise SaveError("type the full path of a folder")
    p = Path(t).expanduser()
    if not p.is_absolute():
        raise SaveError("type the full path of the folder, e.g. " + str(default_folder()))
    if not p.is_dir():
        raise SaveError(f"folder not found: {p}")
    _probe(p)
    return p


def _probe(p: Path):
    try:
        fd, name = tempfile.mkstemp(prefix=".sliceweave-", suffix=".part", dir=p)
        os.close(fd)
        os.unlink(name)
    except OSError as e:
        raise SaveError(f"cannot write to {p}: {e.strerror or e}") from e


def synced_by(p: Path) -> str | None:
    """Name of the cloud service that syncs this folder, as far as the path shows it."""
    low = os.path.normcase(str(p))
    for var in ("OneDrive", "OneDriveCommercial", "OneDriveConsumer"):
        root = os.path.normcase(os.environ.get(var) or "").rstrip("\\/")
        if root and (low == root or low.startswith(root + os.sep)):
            return "OneDrive"
    for part in p.parts:
        for pat, name in SYNC_NAMES:
            if re.fullmatch(pat, part, re.I):
                return name
    return None


def free_name(d: Path, name: str) -> Path:
    """``name``, or ``name (1)``, ``name (2)``, ... if it is taken: nothing is overwritten."""
    p = d / name
    stem, ext = (name[:-7], ".nii.gz") if name.lower().endswith(".nii.gz") else os.path.splitext(name)
    n = 0
    while p.exists():
        n += 1
        p = d / f"{stem} ({n}){ext}"
    return p


def write(d: Path, name: str, content: bytes | Path) -> Path:
    """Write ``content`` (bytes, or a file to copy) to ``d / name`` in one step: a partly written
    file never carries the final name. Returns the path used."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._()-]*", name):
        raise SaveError(f"unexpected file name {name!r}")
    tmp = None
    try:
        if not d.is_dir():
            if d != default_folder():
                raise SaveError(f"folder not found: {d}")
            d.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".sliceweave-", suffix=".part", dir=d)
        with os.fdopen(fd, "wb") as f:
            if isinstance(content, Path):
                with open(content, "rb") as src:
                    while chunk := src.read(1 << 20):
                        f.write(chunk)
            else:
                f.write(content)
        with _lock:
            p = free_name(d, name)
            os.rename(tmp, p)
        tmp = None
        return p
    except OSError as e:
        raise SaveError(f"could not save to {d}: {e.strerror or e}") from e
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def reveal_command(p: Path):
    """The command that shows a saved file (or a folder) in the system's file manager."""
    if os.name == "nt":  # one string: Explorer does not follow the usual quoting of "/select,<path>"
        return f'explorer.exe "{p}"' if p.is_dir() else f'explorer.exe /select,"{p}"'
    if sys.platform == "darwin":
        return ["open", str(p)] if p.is_dir() else ["open", "-R", str(p)]
    return ["xdg-open", str(p if p.is_dir() else p.parent)]


def reveal(p: Path):
    try:
        subprocess.Popen(reveal_command(p), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as e:
        raise SaveError(f"could not open the file manager: {e.strerror or e}") from e
