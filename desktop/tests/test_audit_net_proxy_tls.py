"""Downloads (update.py) go through the proxy Windows is set to use, and when Windows hasn't fetched a
site's root certificate yet, it is asked to and the download is tried once more, with the full certificate check.

A small server on this PC plays the proxy; nothing real is asked. A fresh Windows that lacks a root certificate can't
be made here, so that part is tested with the failure put in place, and Windows' own check is run on a certificate
this PC already has.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_audit_net_proxy_tls.py" -v
"""
from __future__ import annotations

import atexit
import os
import shutil
import ssl
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock
from urllib.error import URLError

CODE = Path(__file__).resolve().parents[1]
if "config" not in sys.modules:
    WORK = tempfile.mkdtemp(prefix="tj-proxy-")
    os.environ["AFTERBELL_JOURNAL_DIR"] = WORK
    atexit.register(shutil.rmtree, WORK, True)
if str(CODE) not in sys.path:
    sys.path.insert(0, str(CODE))

import config  # noqa: E402

DATA = Path(config.DATA_DIR).resolve()
assert Path(tempfile.gettempdir()).resolve() in DATA.parents, f"{DATA} is not a temp folder, refusing to run"

import signed_files  # noqa: E402
import update  # noqa: E402

REFUSED = URLError(ssl.SSLCertVerificationError(1, "certificate verify failed: unable to get local issuer certificate"))


class Proxy(unittest.TestCase):
    """A proxy on this PC: it answers every request itself and remembers what was asked."""

    def setUp(self):
        self.asked: list[str] = []
        case = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                case.asked.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"through": "the proxy"}')

            def log_message(self, *_args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        proxy = f"http://127.0.0.1:{server.server_port}"
        setting = mock.patch.dict(os.environ, {"HTTP_PROXY": proxy, "HTTPS_PROXY": proxy})
        setting.start()
        self.addCleanup(setting.stop)
        for name in ("NO_PROXY", "no_proxy"):
            os.environ.pop(name, None)

    def test_updates_come_through_the_proxy(self):
        url = "http://afterbell-journal.invalid/download/update.json"
        with update._open(url) as answer:
            self.assertEqual(answer.read(), b'{"through": "the proxy"}')
        self.assertEqual(self.asked, [url])

    def test_updates_are_only_passed_on_by_the_updaters_own_rules(self):
        self.assertIn(update._Redirects, self._handlers(lambda *a: update._open(a[0])))

    def _handlers(self, call) -> list:
        made = []
        real = urllib.request.build_opener

        def build(*handlers):
            made.extend(handlers)
            return real(*handlers)

        with mock.patch.object(urllib.request, "build_opener", build):
            result = call("http://afterbell-journal.invalid/x", 5)
            if hasattr(result, "close"):
                result.close()
        return made


class WindowsRoots(unittest.TestCase):
    def setUp(self):
        signed_files._asked.clear()
        self.addCleanup(signed_files._asked.clear)

    def test_tried_once_more_after_windows_is_asked(self):
        tries = iter([REFUSED, b"the file"])

        def attempt():
            got = next(tries)
            if isinstance(got, Exception):
                raise got
            return got

        with mock.patch.object(signed_files, "ask_windows_for_root", return_value=True) as ask:
            self.assertEqual(signed_files.with_windows_roots("https://x.invalid/f", attempt, 5), b"the file")
        ask.assert_called_once_with("https://x.invalid/f", 5)

    def test_a_second_refusal_is_the_answer(self):
        attempt = mock.Mock(side_effect=REFUSED)
        with mock.patch.object(signed_files, "ask_windows_for_root", return_value=True):
            with self.assertRaises(URLError):
                signed_files.with_windows_roots("https://x.invalid/f", attempt, 5)
        self.assertEqual(attempt.call_count, 2)   # never a third try, and never without the check

    def test_other_failures_dont_ask_windows(self):
        for error in (URLError(ConnectionRefusedError()), TimeoutError(), ssl.SSLError("handshake")):
            attempt = mock.Mock(side_effect=error)
            with mock.patch.object(signed_files, "ask_windows_for_root") as ask, self.assertRaises(type(error)):
                signed_files.with_windows_roots("https://x.invalid/f", attempt, 5)
            ask.assert_not_called()
            self.assertEqual(attempt.call_count, 1)

    def test_nothing_to_ask_means_no_second_try(self):
        attempt = mock.Mock(side_effect=REFUSED)
        with mock.patch.object(signed_files, "ask_windows_for_root", return_value=False), self.assertRaises(URLError):
            signed_files.with_windows_roots("https://x.invalid/f", attempt, 5)
        self.assertEqual(attempt.call_count, 1)

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_windows_is_asked_once_in_a_while_and_only_about_https(self):
        with mock.patch.object(signed_files, "_shown_certificates", return_value=[b"cert"]) as shown, \
                mock.patch.object(signed_files, "_windows_checks", return_value=True) as checks:
            self.assertFalse(signed_files.ask_windows_for_root("http://x.invalid/f", 5))
            self.assertTrue(signed_files.ask_windows_for_root("https://x.invalid/f", 5))
            self.assertFalse(signed_files.ask_windows_for_root("https://x.invalid/other", 5))   # the same site, just now
            self.assertTrue(signed_files.ask_windows_for_root("https://y.invalid/f", 5))
        self.assertEqual([c.args[0] for c in shown.call_args_list], ["x.invalid", "y.invalid"])
        checks.assert_called_with([b"cert"], 5)

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_windows_own_check_runs(self):
        stored = [cert for cert, coding, _use in ssl.enum_certificates("ROOT") if coding == "x509_asn"]
        self.assertTrue(stored)
        self.assertTrue(signed_files._windows_checks(stored[:2], 5))
        self.assertFalse(signed_files._windows_checks([b"not a certificate"], 5))
        self.assertFalse(signed_files._windows_checks([], 5))

    def test_updates_use_it(self):
        fresh, refused = [], set()

        def open_it(request, **_kwargs):
            url = getattr(request, "full_url", request)
            if url not in refused:   # the first try at each address is refused
                refused.add(url)
                raise REFUSED
            return mock.MagicMock(**{"__enter__.return_value.read.return_value": b"[]"})

        def build(*handlers):
            self.assertFalse(any(isinstance(h, urllib.request.HTTPSHandler) for h in handlers))   # the default check
            opener = mock.Mock()
            opener.open.side_effect = open_it
            fresh.append(opener)
            return opener

        with mock.patch.object(urllib.request, "build_opener", build), \
                mock.patch.object(signed_files, "ask_windows_for_root", return_value=True) as ask:
            update._open("https://x.invalid/update.json")
        self.assertEqual([c.args[0] for c in ask.call_args_list], ["https://x.invalid/update.json"])
        self.assertGreaterEqual(len(fresh), 2)   # a new opener, so a new certificate check, for each try


if __name__ == "__main__":
    unittest.main()
