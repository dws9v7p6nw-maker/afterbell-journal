"""Checking a signed file, and downloading when Windows lacks a site's root certificate. Used by the updater (update.py).
No Qt here."""
from __future__ import annotations

import _ssl
import base64
import hashlib
import http.client
import json
import ssl
import sys
import threading
import time
import urllib.request
from urllib.parse import urlsplit

MAX_SIZE = 64 * 1024   # bytes: the most a signed file may be


def _log(text: str):
    """Into the app's log, with the time. Never fails (the log needs Qt, which this module doesn't)."""
    try:
        from app_log import log
        log(f"Downloads: {text}")
    except Exception:
        pass


# ---- the signature (Ed25519, RFC 8032) -------------------------------------------------------------------------
# Points are (X, Y, Z, T): x = X/Z, y = Y/Z, xy = T/Z.

P = 2 ** 255 - 19
ORDER = 2 ** 252 + 27742317777372353535851937790883648493
D = -121665 * pow(121666, -1, P) % P
ROOT = pow(2, (P - 1) // 4, P)   # the square root of -1


def _add(a, b):
    e, f = (a[1] - a[0]) * (b[1] - b[0]) % P, (a[1] + a[0]) * (b[1] + b[0]) % P
    g, h = 2 * a[3] * b[3] * D % P, 2 * a[2] * b[2] % P
    e, f, g, h = f - e, h - g, h + g, f + e
    return e * f % P, g * h % P, f * g % P, e * h % P


def _times(n: int, point):
    total = (0, 1, 1, 0)
    while n:
        if n & 1:
            total = _add(total, point)
        point = _add(point, point)
        n >>= 1
    return total


def _point(data: bytes):
    """The point these 32 bytes stand for. Raises ValueError when there is none, or when it has another spelling."""
    y = int.from_bytes(data, "little")
    odd, y = y >> 255, y & (1 << 255) - 1
    if y >= P:
        raise ValueError("not a point")
    square = (y * y - 1) * pow(D * y * y + 1, -1, P) % P
    x = pow(square, (P + 3) // 8, P)
    if (x * x - square) % P:
        x = x * ROOT % P
    if (x * x - square) % P or (odd and not x):
        raise ValueError("not a point")
    if x & 1 != odd:
        x = P - x
    return x, y, 1, x * y % P


BASE = _point((4 * pow(5, -1, P) % P).to_bytes(32, "little"))


def signed(key: bytes, message: bytes, signature: bytes) -> bool:
    """Whether `signature` is the one the private half of `key` gives `message`."""
    if len(key) != 32 or len(signature) != 64:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= ORDER:
        return False
    try:
        a, r = _point(key), _point(signature[:32])
    except ValueError:
        return False
    k = int.from_bytes(hashlib.sha512(signature[:32] + key + message).digest(), "little") % ORDER
    left, right = _times(s, BASE), _add(r, _times(k, a))
    return not ((left[0] * right[2] - right[0] * left[2]) % P or (left[1] * right[2] - right[1] * left[2]) % P)


# ---- the file ---------------------------------------------------------------------------------------------------

def opened(file: bytes, signed_as: bytes, key: bytes, field: str = "sig"):
    """What is inside a signed file. Raises ValueError, KeyError, TypeError or RecursionError when it isn't right.
    `field`: where the signature to check is (update.json has two, one for each key: see update.py)."""
    outer = json.loads(file.decode("utf-8"))
    payload, signature = (base64.b64decode(outer[name], validate=True) for name in ("payload", field))
    if not signed(key, signed_as + payload, signature):
        raise ValueError("the signature is wrong")
    return json.loads(payload.decode("utf-8"))


# ---- when Windows hasn't fetched a site's root certificate yet ----------------------------------------------------
# Python checks a site's certificate against the root certificates Windows has stored. A fresh Windows doesn't store
# them all: it fetches a missing one from Windows Update the first time Windows itself checks a site that needs it
# (Edge, say). Python doesn't trigger that (CPython issue gh-80192), so until then updates
# can't be downloaded. When that is why a download failed, Windows is asked to check the site's certificate itself
# (which fetches the root it needs, when Microsoft trusts it) and the download is tried once more, with the full
# check as always. Nothing is ever downloaded without that check.

ASK_AGAIN = 600   # seconds before Windows is asked again about the same site
_asked: dict[str, float] = {}


def _certificate_refused(error: BaseException) -> bool:
    """Whether a download failed because the site's certificate couldn't be checked."""
    return isinstance(error, ssl.SSLCertVerificationError) or \
        isinstance(getattr(error, "reason", None), ssl.SSLCertVerificationError)


def with_windows_roots(url: str, attempt, timeout: float):
    """attempt(), and when it fails because the site's certificate couldn't be checked, asks Windows to fetch the
    root certificate it needs and tries once more. Raises what the last try raised."""
    try:
        return attempt()
    except OSError as e:   # (an SSL or URL error is an OSError)
        if not _certificate_refused(e) or not ask_windows_for_root(url, timeout):
            raise
    return attempt()


def ask_windows_for_root(url: str, timeout: float) -> bool:
    """Lets Windows check the certificate `url` shows, which makes it fetch a missing root certificate. Waits `timeout`
    seconds at most (Windows may finish later, and then the next try works). False when there was nothing to ask."""
    parts = urlsplit(url)
    if sys.platform != "win32" or parts.scheme != "https" or not parts.hostname:
        return False
    site = f"{parts.hostname}:{parts.port or 443}"
    if time.monotonic() - _asked.get(site, -ASK_AGAIN) < ASK_AGAIN:
        return False
    _asked[site] = time.monotonic()
    done = []

    def ask():
        try:
            done.append(_windows_checks(_shown_certificates(parts.hostname, parts.port or 443, timeout), timeout))
        except Exception as e:   # a site that can't be reached, or Windows saying no: the download fails as it did
            done.append(False)
            _log(f"Windows couldn't be asked about {site}'s certificate ({type(e).__name__}: {e})")

    worker = threading.Thread(target=ask, name="windows-roots", daemon=True)
    worker.start()
    worker.join(timeout)
    _log(f"{site}'s certificate couldn't be checked: Windows was asked to fetch the root certificate it needs "
         f"({'done' if done else 'still going'}), and the download is tried once more")
    return True


def _shown_certificates(host: str, port: int, timeout: float) -> list[bytes]:
    """The certificates the site shows (its own first), going through the proxy Windows uses as the download does.
    Only read, to hand them to Windows: nothing is sent to the site, and nothing is trusted because of this."""
    look = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    look.check_hostname, look.verify_mode = False, ssl.CERT_NONE
    proxy = urllib.request.getproxies().get("https")
    if proxy and not urllib.request.proxy_bypass(host):
        through = urlsplit(proxy if "//" in proxy else "//" + proxy)
        connection = http.client.HTTPSConnection(through.hostname, through.port or 8080, timeout=timeout, context=look)
        connection.set_tunnel(host, port)
    else:
        connection = http.client.HTTPSConnection(host, port, timeout=timeout, context=look)
    try:
        connection.connect()
        sock = connection.sock
        if hasattr(sock, "get_unverified_chain"):   # Python 3.13 on
            chain = list(sock.get_unverified_chain() or [])
        elif hasattr(sock._sslobj, "get_unverified_chain"):   # Python 3.10 to 3.12
            chain = [c.public_bytes(_ssl.ENCODING_DER) for c in sock._sslobj.get_unverified_chain() or []]
        else:
            chain = []
        return chain or [sock.getpeercert(binary_form=True)]
    finally:
        connection.close()


def _windows_checks(certificates: list[bytes], timeout: float) -> bool:
    """Windows' own certificate check (CertGetCertificateChain) on the first certificate, with the others to help it.
    That is what fetches a missing root certificate from Windows Update. True when it ran."""
    import ctypes
    from ctypes import wintypes

    class Uses(ctypes.Structure):   # CERT_ENHKEY_USAGE
        _fields_ = [("cUsageIdentifier", wintypes.DWORD), ("rgpszUsageIdentifier", ctypes.c_void_p)]

    class Usage(ctypes.Structure):   # CERT_USAGE_MATCH
        _fields_ = [("dwType", wintypes.DWORD), ("Usage", Uses)]

    class ChainPara(ctypes.Structure):   # CERT_CHAIN_PARA
        _fields_ = [("cbSize", wintypes.DWORD), ("RequestedUsage", Usage), ("RequestedIssuancePolicy", Usage),
                    ("dwUrlRetrievalTimeout", wintypes.DWORD), ("fCheckRevocationFreshnessTime", wintypes.BOOL),
                    ("dwRevocationFreshnessTime", wintypes.DWORD), ("pftCacheResync", ctypes.c_void_p),
                    ("pStrongSignPara", ctypes.c_void_p), ("dwStrongSignFlags", wintypes.DWORD)]

    encoding = 0x00010001   # X509_ASN_ENCODING | PKCS_7_ASN_ENCODING
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    crypt32.CertCreateCertificateContext.restype = ctypes.c_void_p
    crypt32.CertCreateCertificateContext.argtypes = [wintypes.DWORD, ctypes.c_char_p, wintypes.DWORD]
    crypt32.CertOpenStore.restype = ctypes.c_void_p
    crypt32.CertOpenStore.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
    crypt32.CertAddEncodedCertificateToStore.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_char_p,
                                                         wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    crypt32.CertGetCertificateChain.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                                ctypes.POINTER(ChainPara), wintypes.DWORD, ctypes.c_void_p,
                                                ctypes.POINTER(ctypes.c_void_p)]
    crypt32.CertFreeCertificateChain.argtypes = [ctypes.c_void_p]
    crypt32.CertFreeCertificateContext.argtypes = [ctypes.c_void_p]
    crypt32.CertCloseStore.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    if not certificates or not certificates[0]:
        return False
    first = crypt32.CertCreateCertificateContext(encoding, certificates[0], len(certificates[0]))
    if not first:
        return False
    others = crypt32.CertOpenStore(2, 0, None, 0, None)   # CERT_STORE_PROV_MEMORY: only for this check
    try:
        for certificate in certificates[1:] if others else ():
            crypt32.CertAddEncodedCertificateToStore(others, encoding, certificate, len(certificate), 4, None)
        para = ChainPara(cbSize=ctypes.sizeof(ChainPara), dwUrlRetrievalTimeout=int(timeout * 1000))
        chain = ctypes.c_void_p()
        ran = crypt32.CertGetCertificateChain(None, first, None, others, ctypes.byref(para), 0, None,
                                              ctypes.byref(chain))
        if chain:
            crypt32.CertFreeCertificateChain(chain)
        return bool(ran)
    finally:
        if others:
            crypt32.CertCloseStore(others, 0)
        crypt32.CertFreeCertificateContext(first)
