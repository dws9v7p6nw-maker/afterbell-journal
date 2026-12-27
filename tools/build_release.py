"""Builds the Windows packages of Afterbell Journal (what is in them: desktop/PACKAGING.md). Nothing is signed or uploaded here.

Usage: python -I -B -X utf8 build_release.py <output folder> [folder holding the app, default ../desktop]
Run it with the Python that runs the app: that Python and its libraries are what goes in the packages.
"""
from __future__ import annotations

import hashlib
import importlib.metadata as metadata
import json
import py_compile
import re
import shutil
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PYTHON = Path(sys.base_prefix)
PACKAGES = Path(sys.prefix) / "Lib" / "site-packages"
LIB = f"python{sys.version_info.major}{sys.version_info.minor}"
SETUP = "Afterbell-Journal-Setup.zip"
LONGEST = 145   # letters in the path of an installed file: Windows allows 259, and a user's own folder can take 50 of them

# Python's own library, without what only developers need
NOT_STDLIB = {"__pycache__", "site-packages", "test", "tests", "idlelib", "tkinter", "turtledemo", "lib2to3", "ensurepip",
              "venv", "pydoc_data", "unittest", "turtle.py"}
NOT_DLLS = re.compile(r"_test|_tkinter|tcl|tk8|_ctypes_test|_msi|zlib1|winsound", re.I)
LAUNCHER_DLLS = ("_ctypes.pyd", "libffi-8.dll", "_sqlite3.pyd", "sqlite3.dll")
LIBRARIES = ("numpy", "tzdata")
NOT_LIBRARIES = {"__pycache__", "tests", "test", "f2py", "_pyinstaller", "include", "doc"}
PYSIDE = [
    "__init__.py", "_config.py", "_git_pyside_version.py", "support/__init__.py", "support/deprecated.py",
    "pyside6.abi3.dll", "QtCore.pyd", "QtGui.pyd", "QtWidgets.pyd", "Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll",
    "Qt6Svg.dll", "plugins/platforms/qwindows.dll", "plugins/platforms/qoffscreen.dll",
    "plugins/styles/qmodernwindowsstyle.dll", "plugins/iconengines/qsvgicon.dll",
    *(f"plugins/imageformats/{n}.dll" for n in ("qgif", "qico", "qjpeg", "qsvg", "qtiff", "qwebp")),
]
NOT_APP = {".gitignore", ".venv", "__pycache__", "README.md", "PACKAGING.md", "Afterbell Journal.bat", "requirements.txt",
           "tests"}
APP_FOLDERS = {"fonts"}

# Only hands over to the installer, which runs without a console (pythonw) and speaks in Windows' own message boxes.
# The one case that stays in the console: the zip wasn't unpacked, so there is no Python to show a box with.
STARTER = r"""@echo off
set "FILES=%~dp0files"
if not exist "%FILES%\launcher\pythonw.exe" goto unpack
start "" "%FILES%\launcher\pythonw.exe" "%FILES%\launcher\update_setup.py"
exit /b 0
:unpack
title Install Afterbell Journal
echo Please unpack the download first: right-click the zip file and choose "Extract All".
pause
exit /b 1
"""


def copy(source: Path, target: Path):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)


def compiled(source: Path, target: Path, name: str):
    """`name` is what the file is called in it, so no folder of this PC is."""
    target.parent.mkdir(parents=True, exist_ok=True)
    py_compile.compile(str(source), str(target), name, doraise=True,
                       invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)


def compile_all(folder: Path):
    for source in folder.rglob("*.py"):
        compiled(source, source.parent / "__pycache__" / f"{source.stem}.{sys.implementation.cache_tag}.pyc",
                 source.relative_to(folder).as_posix())


def pack(folder: Path, target: Path):
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as made:
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            info = zipfile.ZipInfo(path.relative_to(folder).as_posix())   # (no dates: the same files give the same package)
            info.compress_type = zipfile.ZIP_STORED if path.suffix == ".zip" else zipfile.ZIP_DEFLATED
            made.writestr(info, path.read_bytes())


def wanted(path: Path, unwanted: set[str]) -> bool:
    return not unwanted.intersection(path.parts) and path.suffix not in (".pyc", ".pyi", ".lib", ".pxd")


def python(folder: Path, work: Path, dlls: list[str]):
    """A Python that only looks in its own folder: nothing else on the PC can get in its way."""
    library = work / "stdlib"
    if not library.exists():
        for source in (PYTHON / "Lib").rglob("*.py"):
            name = source.relative_to(PYTHON / "Lib")
            if wanted(name, NOT_STDLIB):
                compiled(source, (library / name).with_suffix(".pyc"), name.as_posix())
        pack(library, work / f"{LIB}.zip")
    copy(work / f"{LIB}.zip", folder / f"{LIB}.zip")
    (folder / f"{LIB}._pth").write_text(f"{LIB}.zip\n.\n", "ascii")
    for name in ("python.exe", "pythonw.exe", "python3.dll", f"{LIB}.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
        copy(PYTHON / name, folder / name)
    for name in dlls:
        copy(PYTHON / "DLLs" / name, folder / name)
    for source in (HERE / "licences").iterdir():
        copy(source, folder / "licences" / source.name)
    copy(PYTHON / "LICENSE.txt", folder / "licences" / "Python.txt")
    copy(HERE.parent / "LICENSE", folder / "licences" / "Afterbell Journal.txt")


def needed(names) -> set[str]:
    """These libraries, and every library they need that is installed here."""
    found, todo = set(), list(names)
    while todo:
        name = re.match(r"[\w.-]+", todo.pop())[0].lower().replace("_", "-")
        if name in found:
            continue
        try:
            wants = metadata.requires(name) or []
        except metadata.PackageNotFoundError:
            if name in names:
                raise
            continue   # only needed on another system
        found.add(name)
        todo += [want for want in wants if "extra ==" not in want]
    return found


def runtime(folder: Path, work: Path):
    python(folder, work, [p.name for p in (PYTHON / "DLLs").iterdir()
                          if p.suffix in (".pyd", ".dll") and not NOT_DLLS.search(p.name)])
    for name in needed(LIBRARIES):
        for file in metadata.files(name):
            info = file.parts[0].endswith(".dist-info")
            if file.parts[0] == ".." or not wanted(Path(file), NOT_LIBRARIES) \
                    or info and file.name in ("RECORD", "INSTALLER", "REQUESTED", "direct_url.json"):
                continue
            copy(Path(file.locate()), folder / file)
    for name in PYSIDE:
        copy(PACKAGES / "PySide6" / name, folder / "PySide6" / name)
    for source in (PACKAGES / "shiboken6").iterdir():
        if source.is_file() and wanted(source, set()):
            copy(source, folder / "shiboken6" / source.name)
    for source in (PACKAGES / "PySide6").glob("*140*.dll"):   # Microsoft's, which Qt needs
        copy(source, folder / "PySide6" / source.name)


def contents(folder: Path) -> str:
    """The same for the same files. (Python's compiled files can differ each time, so the version of Python counts.)"""
    sums = [sys.version]
    for path in sorted(p for p in folder.rglob("*") if p.is_file() and p.name != f"{LIB}.zip"):
        sums += [path.relative_to(folder).as_posix(), hashlib.sha256(path.read_bytes()).hexdigest()]
    return hashlib.sha256("\n".join(sums).encode()).hexdigest()[:8]


def app(source: Path, folder: Path, runtime_id: str) -> str:
    for path in source.iterdir():
        if path.name in NOT_APP:
            continue
        if path.name not in APP_FOLDERS and path.suffix not in (".py", ".ico"):
            raise SystemExit(f"Does {path.name} belong in the app? Add it to NOT_APP or APP_FOLDERS in {__file__}")
        for file in [path] if path.is_file() else path.rglob("*"):
            if file.is_file():
                copy(file, folder / file.relative_to(source))
    version = re.search(r'^APP_VERSION = "(\d+\.\d+\.\d+)"$', (source / "config.py").read_text("utf-8"), re.M)[1]
    (folder / "build.json").write_text(json.dumps({"version": version, "runtime": runtime_id}), "ascii")
    return version


def build(out: Path, source: Path) -> dict:
    """Makes everything in `out`, which is emptied first. Returns what update.json says."""
    shutil.rmtree(out, ignore_errors=True)
    work, upload, files = out / "work", out / "upload", out / "work" / "setup" / "files"
    upload.mkdir(parents=True)

    runtime(work / "runtime", work)
    runtime_id = contents(work / "runtime")
    compile_all(work / "runtime")
    if long := [p for p in (work / "runtime").rglob("*") if len(str(p.relative_to(work / "runtime"))) > LONGEST]:
        raise SystemExit(f"This file's path is too long to be installed on every PC: {long[0]}")
    version = app(source, work / "app", runtime_id)
    compile_all(work / "app")
    made = {}
    for kind, name in (("app", f"app-{version}.zip"), ("libraries", f"runtime-{runtime_id}.zip")):
        pack(work / name.split("-")[0], upload / name)
        copy(upload / name, files / name)
        data = (upload / name).read_bytes()
        made[kind] = {"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}

    launcher = files / "launcher"
    python(launcher, work, LAUNCHER_DLLS)
    for name in ("update_launcher.py", "update_setup.py", "app.ico"):
        copy(source / name, launcher / name)
    (files.parent / "Install Afterbell Journal.cmd").write_text(STARTER, "ascii", newline="\r\n")
    pack(files.parent, upload / SETUP)
    return {"version": version, "runtime": runtime_id, **made}


if __name__ == "__main__":
    told = build(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else HERE.parent / "desktop")
    print(json.dumps(told, indent=2))
