"""Build the standalone Windows executables with PyInstaller.

Produces in ./dist:
  SliceWeave.exe               one file; double-click to run (unpacks itself to a temp folder)
  SliceWeave-portable.zip      a folder version that starts faster (unzip, run SliceWeave.exe)
  THIRD-PARTY-NOTICES.txt      licenses of the bundled Python and libraries (also inside the portable folder)
  SHA256SUMS.txt, build-report.json

Run on Windows 10/11 x64 with Python 3.13:
  python -m pip install -r requirements.txt "pyinstaller>=6.10,<7"
  python packaging/build_windows.py
(The GitHub workflow .github/workflows/windows-build.yml does exactly this, then tests the .exe.)
The same script builds a Linux or macOS binary when run there.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import zipfile
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
BUILD = ROOT / "build"
NAME = "SliceWeave"
EXCLUDES = ["tkinter", "_tkinter", "pytest", "IPython", "notebook", "pandas", "skimage", "torch", "matplotlib",
            "PyQt5", "PyQt6", "PySide2", "PySide6", "wx", "gi", "sphinx", "docutils", "PIL"]
sys.path.insert(0, str(ROOT))
from sliceweave.config import BASE_VERSION  # noqa: E402


def resolve_version() -> str:
    """The version shown by the program: SLICEWEAVE_VERSION (the release workflow sets it to the release
    tag), else `git describe` (v0.1.2 -> 0.1.2; 3 commits later -> 0.1.2+3.g1a2b3c4), else BASE_VERSION+dev."""
    v = os.environ.get("SLICEWEAVE_VERSION", "").strip()
    if v:
        v = v[1:] if v[:1] in "vV" else v
        if not re.fullmatch(r"\d+\.\d+\.\d+([.+-][0-9A-Za-z.+-]*)?", v):
            raise SystemExit(f"SLICEWEAVE_VERSION {v!r} is not a version like 0.1.2 (tag v0.1.2)")
        return v
    try:
        d = subprocess.run(["git", "describe", "--tags", "--match", "v[0-9]*", "--dirty"], cwd=ROOT,
                           capture_output=True, text=True, timeout=30, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        d = ""
    m = re.fullmatch(r"v(\d+\.\d+\.\d+)(?:-(\d+)-g([0-9a-f]+))?(-dirty)?", d)
    if not m:
        return BASE_VERSION + "+dev"
    local = [f"{m.group(2)}.g{m.group(3)}"] if m.group(2) else []
    local += ["dirty"] if m.group(4) else []
    return m.group(1) + ("+" + ".".join(local) if local else "")


VERSION = resolve_version()


def version_file(path: Path) -> Path:
    """Windows file version resource (Explorer: Properties > Details)."""
    nums = (re.match(r"(\d+)\.(\d+)\.(\d+)", VERSION).groups() + ("0",))[:4]
    t = "(" + ", ".join(nums) + ")"
    path.write_text(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={t}, prodvers={t}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'Research prototype (not a medical device)'),
      StringStruct('FileDescription', 'SliceWeave - research use only'),
      StringStruct('FileVersion', '{VERSION}'),
      StringStruct('InternalName', 'SliceWeave'),
      StringStruct('OriginalFilename', 'SliceWeave.exe'),
      StringStruct('ProductName', 'SliceWeave'),
      StringStruct('ProductVersion', '{VERSION}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
""", encoding="utf-8")
    return path

README = f"""SliceWeave {VERSION} - standalone build
Super-resolution reconstruction of 3-plane 2-D stacks into one isotropic volume:
single-shot T2 (HASTE / SSFSE) for adult, pediatric and fetal brain, and 2-D FLAIR.
RESEARCH USE ONLY - NOT FOR CLINICAL DIAGNOSIS

Nothing to install. Double-click SliceWeave.exe:
  * the one-file version unpacks itself to a temporary folder first, so it takes a little
    longer to start; the portable folder (SliceWeave-portable.zip, unzip and run the
    SliceWeave.exe inside) starts faster;
  * a console window opens and shows a one-time login link;
  * your browser opens SliceWeave at http://127.0.0.1:8766 (this computer only);
  * keep the console window open while you work; close it to stop SliceWeave.

Works offline. Nothing is sent over the network: only 127.0.0.1 can be contacted.
Data are stored in %USERPROFILE%\\SliceWeave-Data (change with --data or SLICEWEAVE_DATA).
Use a computer with full-disk encryption (BitLocker); the console shows its status.

Exports are saved by SliceWeave itself to your Downloads folder (change it in the viewer, Export >
Change). They are not browser downloads, so the browser's download check (Safe Browsing in Chrome,
SmartScreen in Edge) does not see them and sends nothing about them.

From a terminal the same commands as `sliceweave` are available, for example:
  SliceWeave.exe recon --mode fetal -o out.nii.gz <DICOM folders or NIfTI stacks>
  SliceWeave.exe recon --mode flair -o out.nii.gz <DICOM folders or NIfTI stacks>
  SliceWeave.exe doctor      checks the installation and disk encryption
  SliceWeave.exe selftest    end-to-end test on synthetic phantoms (no patient data)
  SliceWeave.exe -h          all commands

The executable is not code-signed. Windows SmartScreen may say "Windows protected your PC":
choose "More info" then "Run anyway", or ask IT to allow or sign it. Managed computers with
application control (AppLocker / WDAC) need IT approval before it can run.

Bundled open-source components and their licenses: THIRD-PARTY-NOTICES.txt.
"""

# packages bundled into the executable (their dependencies are found from the package metadata)
BUNDLED = ["numpy", "scipy", "starlette", "uvicorn", "python-multipart", "pydicom", "python-gdcm"]


def _bundled_distributions() -> dict:
    """The bundled packages and everything they require on this machine (no extras)."""
    from packaging.requirements import Requirement  # a PyInstaller dependency
    found, todo = {}, list(BUNDLED)
    while todo:
        name = todo.pop()
        key = name.lower().replace("_", "-")
        if key in found:
            continue
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue
        found[key] = dist
        for r in dist.requires or []:
            req = Requirement(r)
            if req.marker is None or req.marker.evaluate({"extra": ""}):
                todo.append(req.name)
    return found


def third_party_notices() -> str:
    """License texts of Python and of every bundled package, as their binary licenses require."""
    rule = "=" * 78
    out = [f"SliceWeave {VERSION} - third-party notices",
           "The executable bundles the components below. Each is used under its own license, reproduced",
           "here from the installed package. The executable is built with PyInstaller, whose bootloader is",
           "GPL-2.0 with an exception that allows distribution of built programs under any terms.", ""]
    py_lic = Path(sys.base_prefix) / "LICENSE.txt"
    out += [rule, f"Python {platform.python_version()} (Python Software Foundation License)", rule]
    out.append(py_lic.read_text(encoding="utf-8", errors="replace") if py_lic.is_file()
               else "Python Software Foundation License Version 2: https://docs.python.org/3/license.html")
    for key, dist in sorted(_bundled_distributions().items()):
        md = dist.metadata
        lic = md.get("License-Expression") or ""
        if not lic:
            short = (md.get("License") or "").strip()
            classifiers = [c.split("::")[-1].strip() for c in md.get_all("Classifier") or [] if c.startswith("License ::")]
            lic = short if short and len(short) < 80 and "\n" not in short else "; ".join(classifiers)
        files = [f for f in dist.files or []
                 if str(f).split("/")[0].endswith(".dist-info")
                 and any(w in f.name.upper() for w in ("LICENSE", "LICENSE", "COPYING", "NOTICE"))]
        out += ["", rule, f"{md['Name']} {dist.version}" + (f" ({lic})" if lic else ""), rule]
        texts = []
        for f in sorted(files, key=str):
            try:
                texts.append(f"--- {f.name} ---\n" + dist.locate_file(f).read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
        out.append("\n\n".join(texts) if texts else f"License: {lic or 'see the project page'}"
                   + (f"; {md.get('Home-page') or ''}" if md.get("Home-page") else ""))
    return "\n".join(out).rstrip() + "\n"


def _args(mode: str) -> list[str]:
    sep = os.pathsep
    args = ["--noconfirm", "--clean", "--console", "--name", NAME, f"--{mode}",
            "--paths", str(ROOT),
            "--add-data", f"{ROOT / 'sliceweave' / 'web'}{sep}sliceweave/web",
            "--collect-submodules", "uvicorn", "--collect-submodules", "sliceweave",
            "--hidden-import", "python_multipart", "--hidden-import", "sliceweave._version",
            "--distpath", str(DIST if mode == "onefile" else DIST / "portable"),
            "--workpath", str(BUILD / mode), "--specpath", str(BUILD / mode)]
    for m in EXCLUDES:
        args += ["--exclude-module", m]
    # optional JPEG-family DICOM decoding: pydicom (MIT) + GDCM (BSD), bundled when installed
    if importlib.util.find_spec("pydicom"):
        args += ["--collect-submodules", "pydicom", "--collect-data", "pydicom", "--copy-metadata", "pydicom"]
    if importlib.util.find_spec("gdcm"):
        args += ["--collect-all", "gdcm"]
    if os.name == "nt":
        args += ["--version-file", str(version_file(BUILD / f"version_info_{mode}.txt"))]
    return args + [str(ROOT / "packaging" / "launcher.py")]


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    import PyInstaller.__main__
    modes = ("onefile",) if "--onefile-only" in sys.argv else ("onefile", "onedir")
    shutil.rmtree(DIST, ignore_errors=True)
    shutil.rmtree(BUILD, ignore_errors=True)
    BUILD.mkdir(parents=True)
    stamp = ROOT / "sliceweave" / "_version.py"
    stamp.write_text(f'VERSION = "{VERSION}"  # written by packaging/build_windows.py\n', encoding="utf-8")
    print(f"== SliceWeave {VERSION}", flush=True)
    try:
        for mode in modes:
            print(f"== PyInstaller {mode}", flush=True)
            PyInstaller.__main__.run(_args(mode))
    finally:
        stamp.unlink(missing_ok=True)  # running from source shows BASE_VERSION+dev again
    exe = DIST / (NAME + (".exe" if os.name == "nt" else ""))
    notices = third_party_notices()
    (DIST / "README-WINDOWS.txt").write_text(README, encoding="utf-8")
    (DIST / "THIRD-PARTY-NOTICES.txt").write_text(notices, encoding="utf-8")
    outputs = [exe]
    if "onedir" in modes:
        folder = DIST / "portable" / NAME
        (folder / "README-WINDOWS.txt").write_text(README, encoding="utf-8")
        (folder / "THIRD-PARTY-NOTICES.txt").write_text(notices, encoding="utf-8")
        zpath = DIST / f"{NAME}-portable.zip"
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(folder.rglob("*")):
                if f.is_file():
                    z.write(f, str(Path(NAME) / f.relative_to(folder)))
        outputs.append(zpath)
    sums = {p.name: _sha256(p) for p in outputs}
    (DIST / "SHA256SUMS.txt").write_text("".join(f"{v}  {k}\n" for k, v in sums.items()), encoding="utf-8")
    pkgs = {}
    for name in ("numpy", "scipy", "starlette", "uvicorn", "python-multipart", "pyinstaller", "pydicom",
                 "python-gdcm"):
        try:
            pkgs[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            pkgs[name] = None
    report = {"sliceweave_version": VERSION, "python": platform.python_version(), "platform": platform.platform(),
              "machine": platform.machine(), "packages": pkgs, "sha256": sums,
              "sizes_mb": {p.name: round(p.stat().st_size / 1e6, 1) for p in outputs}}
    (DIST / "build-report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
