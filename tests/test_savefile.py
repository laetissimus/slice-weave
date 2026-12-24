"""Exports written to disk by the program: names, partial files, synced folders, file manager."""
import os
import subprocess
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from sliceweave import savefile

ROOT = Path(__file__).resolve().parents[1]


def test_never_overwrites_and_leaves_no_partial_file(tmp_path):
    a = savefile.write(tmp_path, "C-1_x.nii.gz", b"one")
    b = savefile.write(tmp_path, "C-1_x.nii.gz", a)  # copies a file
    c = savefile.write(tmp_path, "C-1_x.zip", b"z")
    assert [p.name for p in (a, b, c)] == ["C-1_x.nii.gz", "C-1_x (1).nii.gz", "C-1_x.zip"]
    assert b.read_bytes() == b"one" and len(list(tmp_path.iterdir())) == 3
    with pytest.raises(savefile.SaveError):
        savefile.write(tmp_path, "gone.zip", tmp_path / "missing")
    assert len(list(tmp_path.iterdir())) == 3


@pytest.mark.parametrize("name", ["../x.zip", "a/b.zip", "a\\b.zip", "", ".hidden", "c:x.zip"])
def test_refuses_names_that_leave_the_folder(tmp_path, name):
    with pytest.raises(savefile.SaveError):
        savefile.write(tmp_path, name, b"x")
    assert not list(tmp_path.iterdir())


def test_missing_folder_is_an_error_not_created(tmp_path):
    with pytest.raises(savefile.SaveError, match="folder not found"):
        savefile.write(tmp_path / "gone", "a.zip", b"x")


def test_default_folder_is_downloads():
    d = savefile.default_folder()
    assert d.is_absolute() and (os.name == "nt" or d == Path.home() / "Downloads")


@pytest.mark.parametrize("path,name", [
    (PureWindowsPath(r"C:\Users\a\OneDrive - Some Hospital\x"), "OneDrive"), (PureWindowsPath(r"C:\Users\a\Dropbox"), "Dropbox"),
    (PureWindowsPath(r"G:\My Drive\x"), "Google Drive"), (PurePosixPath("/Users/a/Library/Mobile Documents/com~apple~CloudDocs/x"), "iCloud Drive"),
    (PureWindowsPath(r"C:\Users\a\Box\study"), "Box"), (PureWindowsPath(r"C:\Users\a\Downloads"), None),
    (PureWindowsPath(r"D:\Inbox\boxes"), None)])
def test_synced_folders_are_recognized(path, name):
    assert savefile.synced_by(path) == name


def test_onedrive_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("OneDriveCommercial", str(tmp_path / "Work"))
    assert savefile.synced_by(tmp_path / "Work" / "x") == "OneDrive"
    assert savefile.synced_by(tmp_path / "Workbench") is None


def test_file_manager_command(tmp_path):
    f = tmp_path / "a b.zip"
    f.write_bytes(b"x")
    cmd = savefile.reveal_command(f)
    if os.name == "nt":
        assert cmd == f'explorer.exe /select,"{f}"' and savefile.reveal_command(tmp_path) == f'explorer.exe "{tmp_path}"'
    else:
        assert str(cmd[-1]) in (str(f), str(tmp_path))


def test_audit_refuses_browser_downloads(tmp_path):
    """The static audit (also run in CI) fails if a browser download comes back."""
    import shutil
    for d in ("sliceweave", "packaging", "tools"):
        shutil.copytree(ROOT / d, tmp_path / d, ignore=shutil.ignore_patterns("__pycache__", "fonts"))
    audit = [sys.executable, str(tmp_path / "tools" / "audit_network.py")]
    assert subprocess.run(audit, capture_output=True, text=True, timeout=60).returncode == 0
    js = tmp_path / "sliceweave" / "web" / "app.js"
    good = js.read_text(encoding="utf-8")
    for bad in ("window.location.href = `/api/x`;", "URL.createObjectURL(b);", 'el("a", { download: "x.zip" });',
                "await window.showDirectoryPicker();"):
        js.write_text(good + "\n" + bad, encoding="utf-8")
        r = subprocess.run(audit, capture_output=True, text=True, timeout=60)
        assert r.returncode == 1 and "browser download" in r.stdout, bad
    js.write_text(good, encoding="utf-8")
    py = tmp_path / "sliceweave" / "server.py"
    py.write_text(py.read_text(encoding="utf-8") + '\nX = {"Content-Disposition": "attachment"}\n', encoding="utf-8")
    assert subprocess.run(audit, capture_output=True, text=True, timeout=60).returncode == 1
