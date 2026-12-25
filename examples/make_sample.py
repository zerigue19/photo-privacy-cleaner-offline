#!/usr/bin/env python3
"""Create synthetic sample photos with fake metadata for trying the tool.

By Zeraig Amine. The samples are built byte by byte with the standard
library only: a 1x1 JPEG carrying EXIF (with a GPS pointer), XMP and a
comment, and a 1x1 PNG carrying text chunks and an eXIf chunk.
No real photo and no real location are used.
"""
import binascii
import struct
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent


def tiff_with_gps() -> bytes:
    """Minimal little-endian TIFF: Make, DateTime, GPSInfo pointer."""
    header = b"II" + struct.pack("<HI", 42, 8)
    # IFD0 at offset 8: 3 entries, then next-IFD = 0.
    entries = b""
    # Make (0x010F), ASCII, "DemoCam\0" stored after the IFD.
    make_offset = 8 + 2 + 3 * 12 + 4
    entries += struct.pack("<HHI", 0x010F, 2, 8) + struct.pack("<I", make_offset)
    # DateTime (0x0132), ASCII 20 bytes, stored after Make.
    dt_offset = make_offset + 8
    entries += struct.pack("<HHI", 0x0132, 2, 20) + struct.pack("<I", dt_offset)
    # GPSInfo (0x8825), LONG, points past the strings.
    gps_offset = dt_offset + 20
    entries += struct.pack("<HHI", 0x8825, 4, 1) + struct.pack("<I", gps_offset)
    ifd0 = struct.pack("<H", 3) + entries + struct.pack("<I", 0)
    strings = b"DemoCam\x00" + b"2026:12:25 10:32:00\x00"
    # GPS IFD: version + latitude ref only (no coordinates needed to demo).
    gps = struct.pack("<H", 2)
    gps += struct.pack("<HHI", 0x0000, 1, 4) + bytes((2, 3, 0, 0))
    gps += struct.pack("<HHI", 0x0001, 2, 2) + b"N\x00\x00\x00"
    gps += struct.pack("<I", 0)
    return header + ifd0 + strings + gps


def jpeg_segment(marker: int, payload: bytes) -> bytes:
    return b"\xff" + bytes((marker,)) + struct.pack(">H", len(payload) + 2) + payload


def make_jpeg() -> bytes:
    out = bytearray(b"\xff\xd8")  # SOI
    out += jpeg_segment(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")
    out += jpeg_segment(0xE1, b"Exif\x00\x00" + tiff_with_gps())
    out += jpeg_segment(0xE1, b"http://ns.adobe.com/xap/1.0/\x00"
                        b"<x:xmpmeta>demo</x:xmpmeta>")
    out += jpeg_segment(0xFE, b"shot at home, do not share")
    # Minimal quantization + Huffman tables and a 1x1 baseline frame.
    out += jpeg_segment(0xDB, bytes([0]) + bytes([16] * 64))
    sof = struct.pack(">BHHB", 8, 1, 1, 1) + bytes((1, 0x11, 0))
    out += jpeg_segment(0xC0, sof)
    out += jpeg_segment(0xC4, bytes([0x00]) + bytes([0, 1] + [0] * 14) + bytes([0]))
    out += jpeg_segment(0xC4, bytes([0x10]) + bytes([0, 1] + [0] * 14) + bytes([0]))
    sos = bytes([1, 1, 0x00, 0, 63, 0])
    out += jpeg_segment(0xDA, sos)
    out += b"\x7f\xff\xd9"  # tiny scan payload + EOI (demo bytes)
    return bytes(out)


def png_chunk(ctype: bytes, payload: bytes) -> bytes:
    crc = binascii.crc32(ctype + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)


def make_png() -> bytes:
    out = bytearray(b"\x89PNG\r\n\x1a\n")
    out += png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    out += png_chunk(b"tEXt", b"Author\x00Demo User")
    out += png_chunk(b"tEXt", b"Comment\x00taken near home")
    out += png_chunk(b"eXIf", tiff_with_gps())
    out += png_chunk(b"tIME", struct.pack(">HBBBBB", 2026, 12, 25, 10, 32, 0))
    raw = b"\x00\xff\x00\x00"  # filter byte + one red RGB pixel
    out += png_chunk(b"IDAT", zlib.compress(raw))
    out += png_chunk(b"IEND", b"")
    return bytes(out)


def main() -> None:
    (HERE / "sample.jpg").write_bytes(make_jpeg())
    (HERE / "sample.png").write_bytes(make_png())
    print("wrote sample.jpg and sample.png (synthetic, fake metadata)")


if __name__ == "__main__":
    main()
