#!/usr/bin/env python3
"""Tests for photo_privacy_cleaner. By Zeraig Amine."""
import binascii
import json
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "examples"))

import make_sample  # noqa: E402
import photo_privacy_cleaner as ppc  # noqa: E402


class JpegTests(unittest.TestCase):
    def setUp(self):
        self.data = make_sample.make_jpeg()
        self.cleaned, self.report = ppc.process(self.data, "sample.jpg")

    def test_format_and_dimensions(self):
        self.assertEqual(self.report.format, "JPEG")
        self.assertEqual((self.report.width, self.report.height), (1, 1))

    def test_gps_detected(self):
        self.assertTrue(self.report.gps_present)

    def test_exif_fields_named(self):
        self.assertIn("Make", self.report.exif_fields)
        self.assertIn("DateTime", self.report.exif_fields)
        self.assertIn("GPSInfo", self.report.exif_fields)

    def test_metadata_bytes_gone(self):
        self.assertNotIn(b"Exif", self.cleaned)
        self.assertNotIn(b"xmpmeta", self.cleaned)
        self.assertNotIn(b"do not share", self.cleaned)
        self.assertNotIn(b"DemoCam", self.cleaned)

    def test_jfif_and_scan_preserved(self):
        self.assertIn(b"JFIF", self.cleaned)
        self.assertTrue(self.cleaned.endswith(b"\x7f\xff\xd9"))
        self.assertTrue(self.cleaned.startswith(b"\xff\xd8"))

    def test_cleaned_is_clean(self):
        _, again = ppc.process(self.cleaned, "clean.jpg")
        self.assertEqual(again.removed, [])
        self.assertFalse(again.gps_present)

    def test_smaller(self):
        self.assertLess(len(self.cleaned), len(self.data))

    def test_rejects_non_jpeg(self):
        with self.assertRaises(ppc.PhotoError):
            ppc.process(b"\xff\xd8garbage", "x.jpg")

    def test_rejects_truncated_segment(self):
        bad = b"\xff\xd8\xff\xe1\x00\xffshort"
        with self.assertRaises(ppc.PhotoError):
            ppc.process(bad, "x.jpg")

    def test_icc_profile_kept(self):
        seg = make_sample.jpeg_segment(0xE2, b"ICC_PROFILE\x00\x01\x01demo")
        data = self.data[:2] + seg + self.data[2:]
        cleaned, _ = ppc.process(data, "icc.jpg")
        self.assertIn(b"ICC_PROFILE", cleaned)


class PngTests(unittest.TestCase):
    def setUp(self):
        self.data = make_sample.make_png()
        self.cleaned, self.report = ppc.process(self.data, "sample.png")

    def test_format_and_dimensions(self):
        self.assertEqual(self.report.format, "PNG")
        self.assertEqual((self.report.width, self.report.height), (1, 1))

    def test_gps_detected(self):
        self.assertTrue(self.report.gps_present)

    def test_text_keywords_listed(self):
        self.assertEqual(self.report.text_chunks, ["Author", "Comment"])

    def test_metadata_chunks_gone(self):
        for marker in (b"tEXt", b"eXIf", b"tIME", b"Demo User"):
            self.assertNotIn(marker, self.cleaned)

    def test_idat_preserved_byte_for_byte(self):
        idat = make_sample.png_chunk(
            b"IDAT", zlib.compress(b"\x00\xff\x00\x00"))
        self.assertIn(idat, self.cleaned)
        self.assertTrue(self.cleaned.endswith(
            make_sample.png_chunk(b"IEND", b"")))

    def test_cleaned_is_clean(self):
        _, again = ppc.process(self.cleaned, "clean.png")
        self.assertEqual(again.removed, [])

    def test_crc_mismatch_rejected(self):
        bad = bytearray(self.data)
        bad[-20] ^= 0xFF
        with self.assertRaises(ppc.PhotoError):
            ppc.process(bytes(bad), "x.png")

    def test_truncated_rejected(self):
        with self.assertRaises(ppc.PhotoError):
            ppc.process(self.data[:30], "x.png")


class ExifTests(unittest.TestCase):
    def test_big_endian_tiff(self):
        header = b"MM" + struct.pack(">HI", 42, 8)
        entry = struct.pack(">HHI", 0x0110, 2, 4) + b"Cam\x00"
        ifd = struct.pack(">H", 1) + entry + struct.pack(">I", 0)
        fields, gps = ppc.inspect_exif(header + ifd)
        self.assertEqual(fields, ["Model"])
        self.assertFalse(gps)

    def test_garbage_tiff_is_safe(self):
        self.assertEqual(ppc.inspect_exif(b"\x00" * 4), ([], False))
        self.assertEqual(ppc.inspect_exif(b"II" + b"\xff" * 30), ([], False))


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        script = Path(ppc.__file__)
        return subprocess.run(
            [sys.executable, str(script), *args],
            capture_output=True, text=True, timeout=60)

    def test_inspect_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "a.jpg"
            sample.write_bytes(make_sample.make_jpeg())
            result = self.run_cli("inspect", str(sample), "--json")
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)[0]
            self.assertTrue(report["gps_present"])

    def test_clean_writes_copy_and_keeps_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "a.png"
            original = make_sample.make_png()
            sample.write_bytes(original)
            out = Path(tmp) / "out"
            result = self.run_cli("clean", str(sample),
                                  "--out-dir", str(out))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(sample.read_bytes(), original)
            cleaned = (out / "a_clean.png").read_bytes()
            self.assertNotIn(b"tEXt", cleaned)

    def test_clean_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "a.jpg"
            sample.write_bytes(make_sample.make_jpeg())
            out = Path(tmp) / "out"
            first = self.run_cli("clean", str(sample), "--out-dir", str(out))
            self.assertEqual(first.returncode, 0, first.stderr)
            second = self.run_cli("clean", str(sample), "--out-dir", str(out))
            self.assertEqual(second.returncode, 1)
            self.assertIn("refusing to overwrite", second.stderr)

    def test_folder_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "photos"
            folder.mkdir()
            (folder / "a.jpg").write_bytes(make_sample.make_jpeg())
            (folder / "b.png").write_bytes(make_sample.make_png())
            (folder / "notes.txt").write_text("ignore me")
            result = self.run_cli("inspect", str(folder))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("2 file(s)", result.stdout)
            self.assertIn("2 with GPS", result.stdout)

    def test_unsupported_file_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "x.gif"
            bad.write_bytes(b"GIF89a")
            result = self.run_cli("inspect", str(bad))
            self.assertEqual(result.returncode, 1)

    def test_missing_path_errors(self):
        result = self.run_cli("inspect", "/nonexistent/photo.jpg")
        self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()
