"""Updates are only taken when they are signed with the update key (update.py, UPDATE_PUBLIC_KEY), in the field "sig2".

Two keys made up here stand in for real ones. No network.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_audit_net_update_keys.py" -v
"""
from __future__ import annotations

import atexit
import base64
import hashlib
import inspect
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

CODE = Path(__file__).resolve().parents[1]
if "config" not in sys.modules:
    WORK = tempfile.mkdtemp(prefix="tj-keys-")
    os.environ["AFTERBELL_JOURNAL_DIR"] = WORK
    atexit.register(shutil.rmtree, WORK, True)
if str(CODE) not in sys.path:
    sys.path.insert(0, str(CODE))

import config  # noqa: E402

DATA = Path(config.DATA_DIR).resolve()
assert Path(tempfile.gettempdir()).resolve() in DATA.parents, f"{DATA} is not a temp folder, refusing to run"

import signed_files  # noqa: E402
import update  # noqa: E402


class TestKey:
    """An Ed25519 key made up for these tests (RFC 8032, with signed_files.py's arithmetic)."""

    def __init__(self, seed: bytes):
        self._hash = hashlib.sha512(seed).digest()
        self._secret = int.from_bytes(self._hash[:32], "little") & (1 << 254) - 8 | 1 << 254
        self.public = self._bytes(signed_files._times(self._secret, signed_files.BASE))

    @staticmethod
    def _bytes(point) -> bytes:
        x, y, z, _t = point
        inverse = pow(z, -1, signed_files.P)
        return (y * inverse % signed_files.P | (x * inverse % signed_files.P & 1) << 255).to_bytes(32, "little")

    def sign(self, message: bytes) -> str:
        r = int.from_bytes(hashlib.sha512(self._hash[32:] + message).digest(), "little") % signed_files.ORDER
        start = self._bytes(signed_files._times(r, signed_files.BASE))
        k = int.from_bytes(hashlib.sha512(start + self.public + message).digest(), "little")
        return base64.b64encode(start + ((r + k * self._secret) % signed_files.ORDER).to_bytes(32, "little")).decode()


OTHER_KEY = TestKey(b"somebody else's key")
UPDATE_KEY = TestKey(b"stands in for the update key")
TOLD = {"version": "1.0.10", "runtime": "0123abcd",
        "app": {"name": "app-1.0.10.zip", "size": 1, "sha256": "a" * 64},
        "libraries": {"name": "runtime-0123abcd.zip", "size": 2, "sha256": "b" * 64}}


def signed(told: dict, signatures: dict, signed_as: bytes = update.SIGNED_AS) -> bytes:
    """`signatures`: field -> the key that signs in it."""
    payload = json.dumps(told).encode()
    outer = {"payload": base64.b64encode(payload).decode()}
    outer |= {field: key.sign(signed_as + payload) for field, key in signatures.items()}
    return json.dumps(outer).encode()


class TheUpdateKey(unittest.TestCase):
    def test_it_is_a_real_public_key(self):
        self.assertEqual(len(update.UPDATE_PUBLIC_KEY), 32)
        signed_files._point(update.UPDATE_PUBLIC_KEY)   # (raises ValueError when it isn't)

    def test_every_way_in_checks_the_update_key_in_sig2(self):
        import update_view
        for function in (update.read, update.newest, update.look, update_view.Updates.__init__):
            self.assertIs(inspect.signature(function).parameters["key"].default, update.UPDATE_PUBLIC_KEY, function)
        for function in (update.read, update.newest):
            self.assertEqual(inspect.signature(function).parameters["field"].default, "sig2", function)

    def test_only_the_update_key_counts(self):
        self.assertEqual(update.read(signed(TOLD, {"sig2": UPDATE_KEY}), UPDATE_KEY.public).version, "1.0.10")
        for signatures in ({"sig": OTHER_KEY}, {"sig": OTHER_KEY, "sig2": OTHER_KEY}, {"sig": UPDATE_KEY},
                           {"sig": UPDATE_KEY, "sig2": OTHER_KEY}):
            self.assertIsNone(update.read(signed(TOLD, signatures), UPDATE_KEY.public), signatures)

    def test_a_changed_signature_is_refused(self):
        file = json.loads(signed(TOLD, {"sig2": UPDATE_KEY}))
        wrong = bytearray(base64.b64decode(file["sig2"]))
        wrong[5] ^= 1
        file["sig2"] = base64.b64encode(bytes(wrong)).decode()
        self.assertIsNone(update.read(json.dumps(file).encode(), UPDATE_KEY.public))

    def test_another_kind_of_signed_file_cant_pass_for_an_update(self):
        self.assertIsNone(update.read(signed(TOLD, {"sig2": UPDATE_KEY}, b"something-else-v1\n"), UPDATE_KEY.public))

    def test_newest_downloads_and_checks_sig2(self):
        file = signed(TOLD, {"sig2": UPDATE_KEY})

        class Answer:
            def __init__(self):
                self.left = file

            def read1(self, size):
                chunk, self.left = self.left[:size], self.left[size:]
                return chunk

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        with mock.patch.object(update, "_open", side_effect=lambda _url: Answer()):
            self.assertEqual(update.newest("https://x.invalid/", UPDATE_KEY.public).version, "1.0.10")
            with self.assertRaises(update.Problem):
                update.newest("https://x.invalid/", OTHER_KEY.public)


if __name__ == "__main__":
    unittest.main()
