#!/usr/bin/env python3
"""Photo Privacy Cleaner - strip GPS/EXIF/XMP metadata from JPEG and PNG.

By Zeraig Amine. Pure Python 3 standard library, fully offline.

The image data itself is never decoded or recompressed: JPEG entropy-coded
scan data and PNG IDAT chunks are copied byte for byte, so picture quality
is identical. Only metadata segments/chunks are removed.
"""
from __future__ import annotations

import argparse
import binascii
import json
import os
import struct
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

VERSION = "1.0.0"
MAX_BYTES = 200 * 1024 * 1024  # 200 MiB safety limit per file


class PhotoError(Exception):
    """Raised for unreadable or unsupported image data."""


@dataclass
class Report:
    path: str
    format: str
    size_before: int
    size_after: int = 0
    width: int | None = None
    height: int | None = None
    removed: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    exif_fields: list[str] = field(default_factory=list)
    gps_present: bool = False
    text_chunks: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "format": self.format,
            "size_before": self.size_before,
            "size_after": self.size_after,
            "width": self.width,
            "height": self.height,
            "removed": self.removed,
            "kept": self.kept,
            "exif_fields": self.exif_fields,
            "gps_present": self.gps_present,
            "text_chunks": self.text_chunks,
        }


# --------------------------------------------------------------------------
# EXIF (TIFF) inspection - field names only, GPS coordinates are never shown
# --------------------------------------------------------------------------

_TAG_NAMES = {
    0x010F: "Make", 0x0110: "Model", 0x0112: "Orientation",
    0x011A: "XResolution", 0x011B: "YResolution", 0x0128: "ResolutionUnit",
    0x0131: "Software", 0x0132: "DateTime", 0x013B: "Artist",
    0x010E: "ImageDescription", 0x02BC: "XMLPacket",
    0x829A: "ExposureTime", 0x829D: "FNumber", 0x8822: "ExposureProgram",
    0x8827: "ISOSpeedRatings", 0x9000: "ExifVersion",
    0x9003: "DateTimeOriginal", 0x9004: "DateTimeDigitized",
    0x9201: "ShutterSpeedValue", 0x9202: "ApertureValue",
    0x9209: "Flash", 0x920A: "FocalLength",
    0xA002: "PixelXDimension", 0xA003: "PixelYDimension",
    0xA405: "FocalLengthIn35mmFilm", 0xA430: "CameraOwnerName",
    0xA431: "BodySerialNumber", 0xA432: "LensSpecification",
    0xA434: "LensModel", 0xA435: "LensSerialNumber",
}
_TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 9: 4, 10: 8}


def _parse_ifd(tiff: bytes, offset: int, endian: str, fields: list[str],
               depth: int = 0) -> bool:
    """Collect tag names from one IFD. Returns True if a GPS IFD exists."""
    gps = False
    if depth > 4 or offset < 0 or offset + 2 > len(tiff):
        return False
    (count,) = struct.unpack_from(endian + "H", tiff, offset)
    if count > 512:  # sanity bound against corrupt files
        return False
    pos = offset + 2
    for _ in range(count):
        if pos + 12 > len(tiff):
            break
        tag, _typ, _num = struct.unpack_from(endian + "HHI", tiff, pos)
        value_field = tiff[pos + 8:pos + 12]
        if tag == 0x8825:  # GPSInfo pointer
            gps = True
            fields.append("GPSInfo")
        elif tag == 0x8769:  # Exif IFD pointer
            fields.append("ExifIFD")
            sub = struct.unpack(endian + "I", value_field)[0]
            gps = _parse_ifd(tiff, sub, endian, fields, depth + 1) or gps
        elif tag == 0xA005:  # Interoperability IFD pointer
            fields.append("InteropIFD")
        else:
            fields.append(_TAG_NAMES.get(tag, f"Tag0x{tag:04X}"))
        pos += 12
    # Next IFD (thumbnail IFD1) - follow once, bounded by depth.
    if pos + 4 <= len(tiff):
        (nxt,) = struct.unpack_from(endian + "I", tiff, pos)
        if nxt and nxt != offset:
            gps = _parse_ifd(tiff, nxt, endian, fields, depth + 1) or gps
    return gps


def inspect_exif(payload: bytes) -> tuple[list[str], bool]:
    """payload is the TIFF block after the 'Exif\\x00\\x00' header."""
    if len(payload) < 8:
        return [], False
    if payload[:2] == b"II":
        endian = "<"
    elif payload[:2] == b"MM":
        endian = ">"
    else:
        return [], False
    magic, first_ifd = struct.unpack_from(endian + "HI", payload, 2)
    if magic != 42:
        return [], False
    fields: list[str] = []
    gps = _parse_ifd(payload, first_ifd, endian, fields)
    # De-duplicate, keep order.
    seen: list[str] = []
    for name in fields:
        if name not in seen:
            seen.append(name)
    return seen, gps


# --------------------------------------------------------------------------
# JPEG
# --------------------------------------------------------------------------

# APPn / COM segments removed because they can carry private metadata.
# Kept: APP0 JFIF header, APP2 ICC color profile, APP14 Adobe transform -
# these describe how to render the picture, not who/where/when.
_JPEG_REMOVE = {
    0xE1: "APP1 (EXIF/XMP)",
    0xED: "APP13 (Photoshop IRB/IPTC)",
    0xFE: "COM (comment)",
}
_SOF_MARKERS = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
_STANDALONE = {0x01} | set(range(0xD0, 0xD8))  # TEM, RST0-RST7


def clean_jpeg(data: bytes, report: Report) -> bytes:
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        raise PhotoError("not a JPEG file (missing SOI marker)")
    out = bytearray(b"\xff\xd8")
    pos = 2
    saw_sos = False
    while pos < len(data):
        if data[pos] != 0xFF:
            raise PhotoError(f"corrupt JPEG: expected marker at byte {pos}")
        # Skip padding 0xFF bytes.
        marker_pos = pos
        while pos < len(data) and data[pos] == 0xFF:
            pos += 1
        if pos >= len(data):
            raise PhotoError("truncated JPEG: marker without code")
        marker = data[pos]
        pos += 1
        if marker == 0xD9:  # EOI
            out += b"\xff\xd9"
            break
        if marker in _STANDALONE:
            out += bytes((0xFF, marker))
            continue
        if pos + 2 > len(data):
            raise PhotoError("truncated JPEG: segment without length")
        (length,) = struct.unpack_from(">H", data, pos)
        if length < 2 or pos + length > len(data):
            raise PhotoError("corrupt JPEG: segment length out of range")
        segment = data[pos + 2:pos + length]
        raw = data[marker_pos:pos + length]
        if marker == 0xDA:  # SOS: scan data follows until EOI, copy verbatim
            out += raw
            out += data[pos + length:]
            saw_sos = True
            pos = len(data)
            break
        if marker in _SOF_MARKERS and len(segment) >= 5:
            report.height, report.width = struct.unpack_from(">HH", segment, 1)
        if marker in _JPEG_REMOVE:
            label = _JPEG_REMOVE[marker]
            if marker == 0xE1 and segment.startswith(b"Exif\x00\x00"):
                fields, gps = inspect_exif(segment[6:])
                report.exif_fields.extend(
                    f for f in fields if f not in report.exif_fields)
                report.gps_present = report.gps_present or gps
                label = "APP1 EXIF" + (" (GPS present)" if gps else "")
            elif marker == 0xE1 and segment.startswith(
                    b"http://ns.adobe.com/xap/1.0/\x00"):
                label = "APP1 XMP"
            report.removed.append(f"{label} [{length + 2} bytes]")
        else:
            report.kept.append(f"FF{marker:02X} [{length + 2} bytes]")
            out += raw
        pos += length
    if not saw_sos:
        raise PhotoError("corrupt JPEG: no start-of-scan segment found")
    return bytes(out)


# --------------------------------------------------------------------------
# PNG
# --------------------------------------------------------------------------

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_REMOVE = {
    b"eXIf": "eXIf (EXIF)",
    b"tEXt": "tEXt (text)",
    b"zTXt": "zTXt (compressed text)",
    b"iTXt": "iTXt (international text)",
    b"tIME": "tIME (last-modified time)",
}


def clean_png(data: bytes, report: Report) -> bytes:
    if not data.startswith(_PNG_SIGNATURE):
        raise PhotoError("not a PNG file (bad signature)")
    out = bytearray(_PNG_SIGNATURE)
    pos = len(_PNG_SIGNATURE)
    saw_iend = False
    saw_idat = False
    while pos < len(data):
        if pos + 8 > len(data):
            raise PhotoError("truncated PNG: chunk header incomplete")
        (length,) = struct.unpack_from(">I", data, pos)
        ctype = data[pos + 4:pos + 8]
        end = pos + 8 + length + 4
        if end > len(data):
            raise PhotoError(f"truncated PNG: chunk {ctype!r} overruns file")
        payload = data[pos + 8:pos + 8 + length]
        (crc_stored,) = struct.unpack_from(">I", data, pos + 8 + length)
        if binascii.crc32(ctype + payload) & 0xFFFFFFFF != crc_stored:
            raise PhotoError(f"corrupt PNG: CRC mismatch in chunk "
                             f"{ctype.decode('latin1')}")
        if ctype == b"IHDR" and length >= 8:
            report.width, report.height = struct.unpack_from(">II", payload, 0)
        if ctype == b"IDAT":
            saw_idat = True
        if ctype in _PNG_REMOVE:
            label = _PNG_REMOVE[ctype]
            if ctype == b"eXIf":
                fields, gps = inspect_exif(payload)
                report.exif_fields.extend(
                    f for f in fields if f not in report.exif_fields)
                report.gps_present = report.gps_present or gps
                label = "eXIf (EXIF)" + (" (GPS present)" if gps else "")
            if ctype in (b"tEXt", b"zTXt", b"iTXt"):
                keyword = payload.split(b"\x00", 1)[0]
                try:
                    report.text_chunks.append(keyword.decode("latin1"))
                except UnicodeDecodeError:
                    pass
            report.removed.append(f"{label} [{length + 12} bytes]")
        else:
            report.kept.append(
                f"{ctype.decode('latin1')} [{length + 12} bytes]")
            out += data[pos:end]
        if ctype == b"IEND":
            saw_iend = True
            pos = end
            break
        pos = end
    if not saw_iend:
        raise PhotoError("corrupt PNG: no IEND chunk")
    if not saw_idat:
        raise PhotoError("corrupt PNG: no IDAT image data")
    return bytes(out)


# --------------------------------------------------------------------------
# Shared helpers
# --------------------------------------------------------------------------

def detect_format(data: bytes) -> str:
    if data[:2] == b"\xff\xd8":
        return "JPEG"
    if data.startswith(_PNG_SIGNATURE):
        return "PNG"
    raise PhotoError("unsupported format: only JPEG and PNG are handled")


def process(data: bytes, path: str) -> tuple[bytes, Report]:
    fmt = detect_format(data)
    report = Report(path=path, format=fmt, size_before=len(data))
    cleaned = clean_jpeg(data, report) if fmt == "JPEG" \
        else clean_png(data, report)
    report.size_after = len(cleaned)
    return cleaned, report


def read_photo(path: Path) -> bytes:
    size = path.stat().st_size
    if size > MAX_BYTES:
        raise PhotoError(f"{path}: {size} bytes exceeds the "
                         f"{MAX_BYTES // (1024 * 1024)} MiB safety limit")
    if size == 0:
        raise PhotoError(f"{path}: empty file")
    return path.read_bytes()


def write_new(path: Path, data: bytes) -> None:
    """Write atomically and refuse to overwrite an existing file."""
    if path.exists():
        raise PhotoError(f"refusing to overwrite existing file: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.link(tmp, path)  # fails if target appeared meanwhile
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def collect_inputs(paths: list[str], recursive: bool) -> list[Path]:
    found: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            pattern = "**/*" if recursive else "*"
            found.extend(sorted(
                q for q in p.glob(pattern)
                if q.is_file() and q.suffix.lower() in
                (".jpg", ".jpeg", ".png")))
        elif p.is_file():
            found.append(p)
        else:
            raise PhotoError(f"not found: {raw}")
    if not found:
        raise PhotoError("no JPEG/PNG files found in the given paths")
    return found


def describe(report: Report) -> str:
    dims = (f"{report.width}x{report.height}"
            if report.width and report.height else "unknown size")
    lines = [f"{report.path}  [{report.format} {dims}]",
             f"  bytes: {report.size_before} -> {report.size_after}"]
    if report.gps_present:
        lines.append("  GPS location: PRESENT (removed by clean)")
    if report.exif_fields:
        lines.append("  EXIF fields: " + ", ".join(report.exif_fields))
    if report.text_chunks:
        lines.append("  PNG text keywords: " + ", ".join(report.text_chunks))
    if report.removed:
        lines.append("  removed: " + "; ".join(report.removed))
    else:
        lines.append("  removed: nothing (already clean)")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="photo_privacy_cleaner",
        description="Inspect and strip GPS/EXIF/XMP metadata from JPEG "
                    "and PNG photos, offline, without recompressing. "
                    "By Zeraig Amine.")
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {VERSION} by Zeraig Amine")
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser(
        "inspect", help="show metadata found in photos (changes nothing)")
    p_inspect.add_argument("paths", nargs="+", help="files or folders")
    p_inspect.add_argument("--recursive", action="store_true")
    p_inspect.add_argument("--json", action="store_true",
                           help="print a JSON report")

    p_clean = sub.add_parser(
        "clean", help="write cleaned copies (originals are never touched)")
    p_clean.add_argument("paths", nargs="+", help="files or folders")
    p_clean.add_argument("--out-dir", required=True,
                         help="folder for cleaned copies")
    p_clean.add_argument("--suffix", default="_clean",
                         help="suffix added to each file name")
    p_clean.add_argument("--recursive", action="store_true")
    p_clean.add_argument("--json", action="store_true",
                         help="print a JSON report")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        inputs = collect_inputs(args.paths, args.recursive)
    except PhotoError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    reports: list[Report] = []
    failures = 0
    for path in inputs:
        try:
            data = read_photo(path)
            cleaned, report = process(data, str(path))
            if args.command == "clean":
                target = Path(args.out_dir) / (
                    path.stem + args.suffix + path.suffix.lower())
                write_new(target, cleaned)
                # Verify the copy on disk is metadata-free.
                _, check = process(target.read_bytes(), str(target))
                if check.removed or check.gps_present:
                    raise PhotoError(
                        f"verification failed: {target} still has metadata")
            reports.append(report)
        except (PhotoError, OSError) as exc:
            failures += 1
            print(f"error: {path}: {exc}", file=sys.stderr)

    if args.json:
        print(json.dumps([r.to_dict() for r in reports], indent=2))
    else:
        for report in reports:
            print(describe(report))
        if reports:
            saved = sum(r.size_before - r.size_after for r in reports)
            gps = sum(1 for r in reports if r.gps_present)
            print(f"\n{len(reports)} file(s), {saved} metadata bytes "
                  f"removed, {gps} with GPS location.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
