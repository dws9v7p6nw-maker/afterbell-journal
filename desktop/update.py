"""Updates: one small signed file beside the newest release says which version there is. A newer one is downloaded, checked
and unpacked beside the version that is running, and opens from the next start on. No Qt here; update_view.py has the window
part, and update_launcher.py goes back to the version before when a new one doesn't open.
"""
from __future__ import annotations

import base64
import hashlib
import re
import shutil
import sys
import time
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import signed_files
import update_launcher as installed
from config import APP_VERSION

# In front of what is signed, so no other signed file can pass for an update. It can't change: installed copies check it.
SIGNED_AS = b"recap-journal-update-v1\n"
# Updates are signed. Only someone with the private half of this key can send installed copies new code.
UPDATE_PUBLIC_KEY = base64.b64decode("ayfS8BxQ5M28RYnLkM0PGjmPwC3GrB4v/s+KGjkQLnw=")
SIGNATURE = "sig2"          # the field with UPDATE_PUBLIC_KEY's signature
TIMEOUT = 30                   # seconds without an answer
MAX_PACKAGE = 600 * 1024 ** 2  # bytes
HERE = Path(__file__).resolve().parent

_VERSION = re.compile(r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}")
_RUNTIME = re.compile(r"[0-9a-f]{8}")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_SHA256 = re.compile(r"[0-9a-f]{64}")


class Problem(Exception):
    """Why there is no update, in plain words."""


@dataclass(frozen=True)
class Package:
    name: str
    size: int
    sha256: str

    def right(self) -> bool:
        return isinstance(self.name, str) and bool(_NAME.fullmatch(self.name)) and type(self.size) is int \
            and 0 < self.size <= MAX_PACKAGE and isinstance(self.sha256, str) and bool(_SHA256.fullmatch(self.sha256))


@dataclass(frozen=True)
class Update:
    version: str
    runtime: str        # the runtime it needs: only downloaded when this PC doesn't have it yet
    app: Package
    libraries: Package


def read(file: bytes, key: bytes = UPDATE_PUBLIC_KEY, field: str = SIGNATURE) -> Update | None:
    """What a signed update.json says, or None when it isn't exactly as it should be. `field`: which of its signatures
    is checked with `key`."""
    try:
        told = signed_files.opened(file, SIGNED_AS, key, field)
        new = Update(told["version"], told["runtime"], Package(**told["app"]), Package(**told["libraries"]))
        right = _VERSION.fullmatch(new.version) and _RUNTIME.fullmatch(new.runtime) and new.app.right() \
            and new.libraries.right()
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    return new if right else None


# ---- the installed copy ------------------------------------------------------------------------------------------------

def root(here: Path = HERE) -> Path | None:
    """Where the app is installed, or None for a copy that isn't (it runs from its source files)."""
    folder = here.parent.parent
    return folder if here.parent.name == "app" and (folder / "current.json").is_file() else None


def tell_launcher(text: str):
    """It stops listening then, so nothing more is printed."""
    if root() and sys.stdout is not None:
        print(text, flush=True)
        sys.stdout = sys.stderr = None


def restart_command() -> list[str]:
    tell_launcher(installed.NO_WINDOW)   # (it isn't listening any more when the window was up)
    if folder := root():
        return [str(folder / "launcher" / installed.PYTHONW), str(folder / "launcher" / "update_launcher.py")]
    return [sys.executable, *sys.argv]


def tidy(folder: Path):
    """Removes versions and runtimes that nothing opens any more. One that is still in use stays."""
    now = installed.current(folder)
    keep = {now["version"], now["previous"], HERE.name} - {""}
    for old in (folder / "app").iterdir():
        if old.name not in keep:
            installed.remove(old)
    runtimes = {installed.runtime_of(folder, v) for v in keep if (folder / "app" / v).exists()}
    for old in (folder / "runtime").iterdir():
        if old.name not in runtimes:
            installed.remove(old)


# ---- downloading ----------------------------------------------------------------------------------------------------------

class _Redirects(urllib.request.HTTPRedirectHandler):
    """GitHub passes a download on to its file servers. Nobody else is asked."""

    def redirect_request(self, request, response, code, message, headers, url):
        to = urlsplit(url)
        host = to.hostname or ""
        if to.scheme == "https" and (host == "github.com" or host.endswith(".githubusercontent.com")):
            return super().redirect_request(request, response, code, message, headers, url)
        return None


def _open(url: str):
    """A plain request that says nothing about who asks. It goes through the proxy Windows (or HTTPS_PROXY) is set to
    use, like a browser does; what arrives is checked against the signed update.json, so a proxy can't change it. When
    Windows hasn't fetched the site's root certificate yet, it is asked to and the request is tried once more (signed_files.py)."""
    def attempt():
        opener = urllib.request.build_opener(urllib.request.ProxyHandler(), _Redirects)
        opener.addheaders = [("User-Agent", "AfterbellJournal")]
        return opener.open(url, timeout=TIMEOUT)
    return signed_files.with_windows_roots(url, attempt, TIMEOUT)


def newest(address: str, key: bytes = UPDATE_PUBLIC_KEY, field: str = SIGNATURE) -> Update:
    """The newest release. Raises Problem, OSError or HTTPException."""
    end = time.monotonic() + TIMEOUT
    file = b""
    with _open(address + "update.json") as response:
        while chunk := response.read1(signed_files.MAX_SIZE + 1 - len(file)):
            file += chunk
            if len(file) > signed_files.MAX_SIZE or time.monotonic() > end:
                raise Problem("The answer about updates wasn't right.")
    new = read(file, key, field)
    if new is None:
        raise Problem("The answer about updates wasn't right.")
    return new


def look(address: str, key: bytes = UPDATE_PUBLIC_KEY) -> Update | None:
    """The newest release, when it is newer than this version."""
    new = newest(address, key)
    return new if installed.number(new.version) > installed.number(APP_VERSION) else None


def _download(address: str, package: Package, folder: Path) -> Path:
    path = folder / package.name
    got, size = hashlib.sha256(), 0
    with _open(address + package.name) as response, open(path, "wb") as file:
        while chunk := response.read(256 * 1024):
            size += len(chunk)
            if size > package.size:
                break
            got.update(chunk)
            file.write(chunk)
    if size != package.size or got.hexdigest() != package.sha256:
        raise Problem("The download was damaged.")
    return path


def install(new: Update, address: str, folder: Path):
    """Downloads `new` and puts it beside this version; it opens from the next start on. Raises Problem, OSError or
    HTTPException, and then nothing has changed."""
    downloads = folder / "download"
    shutil.rmtree(downloads, ignore_errors=True)   # what an interrupted download left
    downloads.mkdir()
    try:
        if not (folder / "runtime" / new.runtime).exists():
            installed.unpack(_download(address, new.libraries, downloads), folder / "runtime" / new.runtime)
        installed.unpack(_download(address, new.app, downloads), folder / "app" / new.version)
        if installed.runtime_of(folder, new.version) != new.runtime:
            raise Problem("The update doesn't fit together.")
    except (zipfile.BadZipFile, KeyError, ValueError) as e:
        raise Problem("The update couldn't be unpacked.") from e
    finally:
        shutil.rmtree(downloads, ignore_errors=True)
    installed.set_current(folder, new.version, previous=APP_VERSION)
