"""Stdlib unit tests for scripts/build_data_iso.py."""

from __future__ import annotations

import hashlib
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import build_data_iso


class TestBuildDataIso(unittest.TestCase):
    def test_roundtrip_and_unicode_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            src = base / "src"
            (src / "nested").mkdir(parents=True)
            (src / "empty.txt").write_bytes(b"")
            (src / "nested" / "café-résumé-long-filename.txt").write_text("unicode-ok", encoding="utf-8")
            emoji_name = ("🔒" * 20) + ".txt"
            (src / emoji_name).write_bytes(os.urandom(5000))

            iso = base / "out.iso"
            stats = build_data_iso.build_iso(src, iso, "RATAN_UNIT")
            self.assertEqual(stats["files"], 3)
            self.assertTrue(iso.exists())

            verified = build_data_iso.verify_iso(iso, src)
            self.assertEqual(verified["verified_files"], 3)

    def test_overlong_unicode_names_truncate_and_dedup(self) -> None:
        import struct

        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            src = base / "src"
            src.mkdir()
            p1 = src / (("🔒" * 40) + "_a.txt")
            p2 = src / (("🔒" * 40) + "_b.txt")
            p1.write_bytes(b"payload-1")
            p2.write_bytes(b"payload-2")
            expected_digests = sorted([
                hashlib.sha256(b"payload-1").hexdigest(),
                hashlib.sha256(b"payload-2").hexdigest(),
            ])

            iso = base / "long.iso"
            stats = build_data_iso.build_iso(src, iso, "RATAN_LONG")
            self.assertEqual(stats["files"], 2)

            data = iso.read_bytes()
            svd = data[17 * build_data_iso.SECTOR : 18 * build_data_iso.SECTOR]
            root_lba = struct.unpack("<I", svd[158:162])[0]
            root_sz = struct.unpack("<I", svd[166:170])[0]
            dir_buf = data[root_lba * build_data_iso.SECTOR : root_lba * build_data_iso.SECTOR + root_sz]

            pos = 0
            names: list[str] = []
            digests: list[str] = []
            while pos < len(dir_buf) and dir_buf[pos] != 0:
                rec_len = dir_buf[pos]
                ent_lba = struct.unpack("<I", dir_buf[pos + 2 : pos + 6])[0]
                ent_sz = struct.unpack("<I", dir_buf[pos + 10 : pos + 14])[0]
                id_len = dir_buf[pos + 32]
                ident = dir_buf[pos + 33 : pos + 33 + id_len]
                pos += rec_len
                if ident in (b"\x00", b"\x01"):
                    continue
                self.assertLessEqual(len(ident), 128)
                decoded = ident.decode("utf-16-be")
                self.assertEqual(decoded.encode("utf-16-be"), ident)
                self.assertTrue(decoded.endswith(";1"))
                names.append(decoded)
                content = data[ent_lba * build_data_iso.SECTOR : ent_lba * build_data_iso.SECTOR + ent_sz]
                digests.append(hashlib.sha256(content).hexdigest())

            self.assertEqual(len(names), 2)
            self.assertEqual(len(set(names)), 2)
            self.assertEqual(sorted(digests), expected_digests)

    def test_truncate_utf16be_no_split_surrogate(self) -> None:
        text = "A" + ("😀" * 50)
        truncated = build_data_iso._truncate_utf16be(text, 124)
        self.assertLessEqual(len(truncated), 124)
        decoded = truncated.decode("utf-16-be")
        self.assertTrue(decoded.startswith("A"))
        # Must re-encode identically (no unpaired surrogates).
        self.assertEqual(decoded.encode("utf-16-be"), truncated)

        used: set[bytes] = set()
        jname = build_data_iso._joliet_name("😀" * 50 + ".txt", False, used)
        self.assertLessEqual(len(jname), 128)
        self.assertTrue(jname.decode("utf-16-be").endswith(";1"))

    def test_symlink_skipped_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            outside = base / "secret.txt"
            outside.write_text("DO_NOT_INCLUDE", encoding="utf-8")
            src = base / "src"
            src.mkdir()
            (src / "public.txt").write_text("ok", encoding="utf-8")
            (src / "link.txt").symlink_to(outside)

            iso = base / "safe.iso"
            stats = build_data_iso.build_iso(src, iso, "RATAN_SAFE")
            self.assertEqual(stats["files"], 1)
            verified = build_data_iso.verify_iso(iso, src)
            self.assertEqual(verified["verified_files"], 1)
            self.assertNotIn(b"DO_NOT_INCLUDE", iso.read_bytes())

    def test_out_iso_inside_src_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = pathlib.Path(tmp) / "src"
            src.mkdir()
            (src / "a.txt").write_text("hello", encoding="utf-8")
            with self.assertRaises(ValueError):
                build_data_iso.build_iso(src, src / "inside.iso", "RATAN_BAD")

    def test_source_date_epoch_reproducible(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            src = base / "src"
            src.mkdir()
            (src / "file.txt").write_text("deterministic", encoding="utf-8")
            iso1 = base / "one.iso"
            iso2 = base / "two.iso"
            with mock.patch.dict(os.environ, {"SOURCE_DATE_EPOCH": "1700000000"}):
                build_data_iso.build_iso(src, iso1, "RATAN_REPRO")
                os.utime(src / "file.txt", (1710000000, 1710000000))
                build_data_iso.build_iso(src, iso2, "RATAN_REPRO")
            h1 = hashlib.sha256(iso1.read_bytes()).hexdigest()
            h2 = hashlib.sha256(iso2.read_bytes()).hexdigest()
            self.assertEqual(h1, h2)

    def test_invalid_source_date_epoch_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            src = base / "src"
            src.mkdir()
            for bad in ("-5", "not-a-number"):
                with mock.patch.dict(os.environ, {"SOURCE_DATE_EPOCH": bad}), self.assertRaises(ValueError):
                    build_data_iso.build_iso(src, base / "x.iso", "RATAN_BAD")

    def test_verify_iso_rejects_corrupt_header_and_reclen(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            src = base / "src"
            src.mkdir()
            (src / "hello.txt").write_text("world", encoding="utf-8")
            iso = base / "valid.iso"
            build_data_iso.build_iso(src, iso, "RATAN_CORRUPT")

            raw = bytearray(iso.read_bytes())
            # Corrupt PVD identifier -> must raise ValueError (even under python3 -O).
            bad_pvd = base / "bad_pvd.iso"
            mut = bytearray(raw)
            mut[16 * build_data_iso.SECTOR + 1] = ord("X")
            bad_pvd.write_bytes(mut)
            with self.assertRaises(ValueError):
                build_data_iso.verify_iso(bad_pvd, src)

            # Corrupt Joliet SVD root record length to < 34 -> must raise ValueError.
            bad_rec = base / "bad_rec.iso"
            mut2 = bytearray(raw)
            mut2[17 * build_data_iso.SECTOR + 156] = 10
            bad_rec.write_bytes(mut2)
            with self.assertRaises(ValueError):
                build_data_iso.verify_iso(bad_rec, src)


if __name__ == "__main__":
    unittest.main()
