"""Installs Afterbell Journal for this Windows user, with no admin rights, and removes it again. The journal itself is somewhere
else (update_launcher.journal) and is never touched. Runs on the small Python that comes with it (see update_launcher.py).
"""
from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import threading
import uuid
import winreg
import zipfile
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import update_launcher as installed
from update_launcher import NAME, OLD_NAME, PYTHONW

HERE = Path(__file__).resolve().parent
APP_ID = "AfterbellJournal.App"   # as in main.py: the taskbar then knows that the window belongs to the shortcut
SPACE = 500 * 1024 ** 2       # what the installer asks to be free


class Problem(Exception):
    """Something the user can read about and fix."""


# ---- Windows: special folders and shortcuts -------------------------------------------------------------------------

def _guid(text: str):
    return (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


def special_folder(guid: str) -> Path:
    path = ctypes.c_wchar_p()
    if ctypes.windll.shell32.SHGetKnownFolderPath(_guid(guid), 0, None, ctypes.byref(path)):
        raise OSError("Windows didn't say where the folder for the shortcut is")
    try:
        return Path(path.value)
    finally:
        ctypes.windll.ole32.CoTaskMemFree(path)


def _call(thing, method: int, *args):
    """Calls a method of a COM object by its place in the object's table."""
    table = ctypes.cast(thing, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *map(type, args))(table[method])(thing, *args)


class _Text(ctypes.Structure):
    """A PROPVARIANT that holds text."""
    _fields_ = [("kind", ctypes.c_ushort), ("_", ctypes.c_ushort * 3), ("text", ctypes.c_wchar_p), ("__", ctypes.c_void_p)]


class _Key(ctypes.Structure):
    _fields_ = [("set", ctypes.c_byte * 16), ("number", wintypes.DWORD)]


def shortcut(path: Path, program: Path, arguments: str, icon: Path):
    ole = ctypes.windll.ole32
    ole.CoInitialize(None)

    def interface(thing, guid: str):
        found = ctypes.c_void_p()
        _call(thing, 0, ctypes.pointer(_guid(guid)), ctypes.pointer(found))   # QueryInterface
        return found

    link = ctypes.c_void_p()
    if ole.CoCreateInstance(_guid("00021401-0000-0000-c000-000000000046"), None, 1,
                            _guid("000214f9-0000-0000-c000-000000000046"), ctypes.byref(link)):
        raise OSError("Windows couldn't make the shortcut")
    things = [link]
    try:
        _call(link, 20, ctypes.c_wchar_p(str(program)))      # SetPath
        _call(link, 11, ctypes.c_wchar_p(arguments))         # SetArguments
        _call(link, 17, ctypes.c_wchar_p(str(icon)), ctypes.c_int(0))   # SetIconLocation
        store = interface(link, "886d8eeb-8cf2-4446-8d02-cdba1dbdcf99")
        things.append(store)
        key = _Key(_guid("9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3"), 5)   # PKEY_AppUserModel_ID
        _call(store, 6, ctypes.pointer(key), ctypes.pointer(_Text(31, text=APP_ID)))   # SetValue
        _call(store, 7)                                      # Commit
        file = interface(link, "0000010b-0000-0000-c000-000000000046")
        things.append(file)
        path.parent.mkdir(parents=True, exist_ok=True)
        _call(file, 6, ctypes.c_wchar_p(str(path)), ctypes.c_int(1))    # Save
    finally:
        for thing in reversed(things):
            _call(thing, 2)                                  # Release


# ---- where everything goes --------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Places:
    root: Path
    shortcuts: tuple[Path, ...]
    registry: str   # under HKEY_CURRENT_USER: what "Installed apps" in Windows' Settings shows
    old_shortcuts: tuple[Path, ...] = ()   # the same ones under the app's old name
    old_registry: str = ""


def places() -> Places:
    programs = Path(os.environ["LOCALAPPDATA"]) / "Programs"
    root, old = programs / NAME, programs / OLD_NAME
    if (old / "current.json").is_file() and not (root / "current.json").is_file():
        root = old   # it was installed under the old name: it stays in that folder, so there is only ever one of it
    folders = [special_folder(guid) for guid in (
        "b4bfcc3a-db2c-424c-b029-7fe99a87c641",     # Desktop
        "a77f5d77-2e2b-44c3-a6a2-aba601054a51")]    # Start menu
    registry = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    return Places(root, tuple(f / f"{NAME}.lnk" for f in folders), rf"{registry}\{NAME}",
                  tuple(f / f"{OLD_NAME}.lnk" for f in folders), rf"{registry}\{OLD_NAME}")


# ---- installing ------------------------------------------------------------------------------------------------------

def install(files: Path, to: Places, say=print) -> str:
    """Installs what is in `files`, over an older version or the same one. Returns the version."""
    packages = {p.stem.split("-")[0]: p for p in files.glob("*-*.zip")}
    if set(packages) != {"app", "runtime"}:
        raise Problem("Some files are missing. Download Afterbell Journal again.")
    version, runtime = (packages[kind].stem.split("-")[1] for kind in ("app", "runtime"))
    root, previous = to.root, ""
    try:
        previous = installed.current(root)["version"]
    except (OSError, ValueError, KeyError):
        pass   # nothing is installed yet, or it is broken and gets repaired
    if previous and installed.number(previous) > installed.number(version):
        raise Problem(f"Version {previous} is already installed, and it is newer than this one ({version}).")
    root.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(root).free < SPACE:
        raise Problem("There isn't enough room on this PC. Afterbell Journal needs 500 MB free while it installs.")
    try:
        say("Copying the files. This can take a few minutes...")
        for kind, name in (("runtime", runtime), ("app", version)):
            (root / kind).mkdir(exist_ok=True)
            installed.unpack(packages[kind], root / kind / name)
        part = root / "launcher.part"
        shutil.rmtree(part, ignore_errors=True)
        shutil.copytree(HERE, part, ignore=shutil.ignore_patterns("__pycache__"))
        installed.swap_in(part, root / "launcher")
    except PermissionError as e:
        raise Problem(f"Close Afterbell Journal, then start this again.\n({e})") from e
    except zipfile.BadZipFile as e:
        raise Problem("The download is damaged. Download Afterbell Journal again.") from e
    installed.set_current(root, version, previous if previous != version else "")
    for path in to.shortcuts:
        _shortcut_to(root, path)
    register(to)
    forget_old_name(to)
    return version


def _shortcut_to(root: Path, path: Path):
    launcher = root / "launcher"
    shortcut(path, launcher / PYTHONW, f'"{launcher / "update_launcher.py"}"', launcher / "app.ico")


def register(to: Places):
    """The line in "Installed apps"."""
    root, launcher = to.root, to.root / "launcher"
    size = sum(p.stat().st_size for p in root.rglob("*") if p.is_file()) // 1024
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, to.registry) as key:
        for name, value in (("DisplayName", NAME), ("Publisher", NAME), ("DisplayIcon", str(launcher / "app.ico")),
                            ("InstallLocation", str(root)),
                            ("UninstallString", f'"{launcher / PYTHONW}" "{launcher / "update_setup.py"}" remove')):
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
        for name, value in (("NoModify", 1), ("NoRepair", 1), ("EstimatedSize", size)):
            winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, value)


def _unregister(registry: str):
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, registry)
    except FileNotFoundError:
        pass


def forget_old_name(to: Places):
    for path in to.old_shortcuts:
        path.unlink(missing_ok=True)
    if to.old_registry:
        _unregister(to.old_registry)


def take_new_name(to: Places, app: Path):
    """A copy that was installed under the old name and has updated itself: its shortcuts, its line in "Installed apps" and
    its launcher get the new name. `app`: the folder of the version that runs. Nothing to do once that is done."""
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CURRENT_USER, to.old_registry))
    except FileNotFoundError:
        return
    launcher = to.root / "launcher"
    for name in ("update_launcher.py", "update_setup.py"):
        part = launcher / f"{name}.part"
        shutil.copyfile(app / name, part)
        os.replace(part, launcher / name)
    for path, old in zip(to.shortcuts, to.old_shortcuts):
        if old.exists():   # one that the user removed stays away
            _shortcut_to(to.root, path)
    register(to)
    forget_old_name(to)   # last: until then the next start does all of it again


def uninstall(of: Places):
    """Removes everything `install` made, except the launcher's folder: it runs this."""
    for kind in ("app", "runtime"):
        if not installed.remove(of.root / kind):
            raise Problem("Close Afterbell Journal first, then remove it again.")
    for path in of.shortcuts:
        path.unlink(missing_ok=True)
    forget_old_name(of)
    for path in of.root.glob("*"):
        if path.is_file():
            path.unlink()
    shutil.rmtree(of.root / "download", ignore_errors=True)
    _unregister(of.registry)


def remove_launcher(root: Path):
    """Once this program has closed."""
    subprocess.Popen(f'cmd /d /c ping -n 4 127.0.0.1 >nul & rmdir /s /q "{root / "launcher"}" & rmdir "{root}"',
                     cwd=root.parent, creationflags=subprocess.CREATE_NO_WINDOW)


INSTALLING = f"Installing {NAME}"   # the title of the box shown while it installs


def log(text: str):
    """The installer runs without a console (pythonw), so what it does is written to install.log beside the app."""
    try:
        root = places().root
        root.mkdir(parents=True, exist_ok=True)
        with open(root / "install.log", "a", encoding="utf-8") as file:
            file.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {text}\n")
    except OSError:
        pass   # a log that can't be written mustn't stop the install


def _working_box():
    """Shows "Installing…" until _close_working_box(). It has an OK button only because Windows' boxes all do."""
    threading.Thread(target=ctypes.windll.user32.MessageBoxW, daemon=True, args=(
        None, f"{NAME} is being installed. It takes a minute or two, and opens by itself when it's done.", INSTALLING,
        0x40 | 0x10000)).start()


def _close_working_box():
    window = ctypes.windll.user32.FindWindowW("#32770", INSTALLING)
    if window:
        ctypes.windll.user32.PostMessageW(window, 0x0010, 0, 0)   # WM_CLOSE


def main(remove: bool) -> int:
    to = places()   # once: which folder it is depends on what is installed
    try:
        if not remove:
            log(f"Installing {NAME} from {HERE.parent}")
            _working_box()
            try:
                version = install(HERE.parent, to, say=log)
            finally:
                _close_working_box()
            log(f"Version {version} is installed. Opening it.")
            launcher = to.root / "launcher"
            subprocess.Popen([launcher / PYTHONW, launcher / "update_launcher.py"], cwd=launcher.parent)
        elif installed.ask(f"Remove {NAME} from this PC?\n\nYour journal stays, in {installed.journal().parent}"):
            uninstall(to)
            installed.say(f"{NAME} is removed. Your journal is still in {installed.journal().parent}")
            remove_launcher(to.root)
        return 0
    except (Problem, OSError) as e:
        text = f"{e}" if isinstance(e, Problem) else f"Something went wrong: {e}"
        log(text)
        installed.say(text)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] == ["remove"]))
