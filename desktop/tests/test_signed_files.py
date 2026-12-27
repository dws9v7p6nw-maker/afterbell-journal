"""The signature check of signed_files.py (Ed25519), which the updater relies on, against the examples in the standard.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_signed_files.py" -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
if str(CODE) not in sys.path:
    sys.path.insert(0, str(CODE))

import signed_files  # noqa: E402


class Signature(unittest.TestCase):
    RFC_8032 = [   # section 7.1: public key, message, signature
        ("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", "",
         "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24"
         "655141438e7a100b"),
        ("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", "72",
         "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aee"
         "b00d291612bb0c00"),
        ("fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025", "af82",
         "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28d"
         "c027beceea1ec40a"),
    ]

    def test_rfc_8032(self):
        for vector in self.RFC_8032:
            key, message, signature = map(bytes.fromhex, vector)
            self.assertTrue(signed_files.signed(key, message, signature))
            self.assertFalse(signed_files.signed(key, message + b"x", signature))
            for i in (0, 31, 32, 63):
                changed = bytearray(signature)
                changed[i] ^= 1
                self.assertFalse(signed_files.signed(key, message, bytes(changed)), i)

    def test_a_signature_has_one_spelling(self):
        key, message, signature = map(bytes.fromhex, self.RFC_8032[1])
        s = int.from_bytes(signature[32:], "little") + signed_files.ORDER   # the same number, as far as the sum is concerned
        self.assertFalse(signed_files.signed(key, message, signature[:32] + s.to_bytes(32, "little")))

    def test_bad_points_and_lengths(self):
        key, message, signature = map(bytes.fromhex, self.RFC_8032[1])
        zero_but_odd = (1 | 1 << 255).to_bytes(32, "little")
        for bad in (signed_files.P.to_bytes(32, "little"), b"\xff" * 32, (2).to_bytes(32, "little"), zero_but_odd):
            with self.assertRaises(ValueError):
                signed_files._point(bad)
            self.assertFalse(signed_files.signed(bad, message, signature))
            self.assertFalse(signed_files.signed(key, message, bad + signature[32:]))
        self.assertFalse(signed_files.signed(key, message, signature + b"\0"))
        self.assertFalse(signed_files.signed(key[:31], message, signature))


if __name__ == "__main__":
    unittest.main()
