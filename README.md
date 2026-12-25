# Photo Privacy Cleaner (offline)

Inspect and strip GPS, EXIF, XMP and text metadata from JPEG and PNG
photos **before you share them** — fully offline, no upload, no account,
no dependencies.

**By Zeraig Amine** · Python 3.10+ · standard library only · MIT license

## Why

A phone photo can quietly carry the exact GPS coordinates of your home,
the camera serial number, the date and time, and even your name. Most
"remove EXIF online" sites ask you to upload that photo to a stranger's
server first. This tool does the job on your own machine and proves what
it removed.

## What it does

- **Inspect** JPEG/PNG files or whole folders: dimensions, EXIF field
  names, whether GPS location is present, PNG text keywords, and exactly
  which metadata blocks would be removed (with byte counts). GPS
  coordinates themselves are never printed.
- **Clean** writes copies with the metadata removed. Originals are never
  touched, existing files are never overwritten, and every cleaned copy
  is re-read and verified metadata-free before the run reports success.
- **No recompression.** JPEG scan data and PNG `IDAT` chunks are copied
  byte for byte, so picture quality is bit-identical. The JFIF header,
  ICC color profile and Adobe transform are kept because they describe
  how to render the picture, not who/where/when.
- Removed: JPEG `APP1` EXIF, `APP1` XMP, `APP13` Photoshop/IPTC, `COM`
  comments; PNG `eXIf`, `tEXt`, `zTXt`, `iTXt`, `tIME`.
- Safety: 200 MiB per-file limit, corrupt/truncated files and PNG CRC
  mismatches are rejected with a clear error, atomic writes.

## Quick start

```bash
# 1. Create the synthetic demo photos (fake metadata, no real location)
python examples/make_sample.py

# 2. See what is hiding in them
python photo_privacy_cleaner.py inspect examples/sample.jpg examples/sample.png

# 3. Write cleaned copies
python photo_privacy_cleaner.py clean examples/sample.jpg examples/sample.png --out-dir cleaned

# Real use: a whole folder, recursively, with a JSON report
python photo_privacy_cleaner.py clean ~/Pictures/holiday --recursive --out-dir ~/Pictures/holiday-clean --json
```

Real output of step 2 on the demo photos:

```text
examples/sample.jpg  [JPEG 1x1]
  bytes: 367 -> 159
  GPS location: PRESENT (removed by clean)
  EXIF fields: Make, DateTime, GPSInfo
  removed: APP1 EXIF (GPS present) [118 bytes]; APP1 XMP [60 bytes]; COM (comment) [30 bytes]
examples/sample.png  [PNG 1x1]
  bytes: 271 -> 69
  GPS location: PRESENT (removed by clean)
  EXIF fields: Make, DateTime, GPSInfo
  PNG text keywords: Author, Comment
  removed: tEXt (text) [28 bytes]; tEXt (text) [35 bytes]; eXIf (EXIF) (GPS present) [120 bytes]; tIME (last-modified time) [19 bytes]

2 file(s), 410 metadata bytes removed, 2 with GPS location.
```

## Options

| Command | Meaning |
|---|---|
| `inspect PATH... [--recursive] [--json]` | Report metadata, change nothing |
| `clean PATH... --out-dir DIR [--suffix _clean] [--recursive] [--json]` | Write verified cleaned copies |

Exit codes: `0` all files OK, `1` some file failed, `2` bad arguments or
missing paths.

## Tests

```bash
python -m unittest discover -s tests -v
```

26 tests, all passing: EXIF/GPS detection (little- and big-endian TIFF),
XMP/comment/IPTC and PNG text/eXIf/tIME removal, byte-identical image
data, ICC profile preserved, CRC and truncation rejection, overwrite
refusal, folder batching, JSON report, originals untouched.

## Honest limits

- JPEG and PNG only. HEIC, WebP, TIFF and RAW files are reported as
  unsupported rather than guessed at.
- Metadata embedded *inside* the picture itself (a visible sign, a
  watermark, steganography) is out of scope.
- A JPEG thumbnail inside EXIF is removed together with the EXIF block.
- The demo photos are synthetic 1x1 images built byte by byte; the tool
  itself works on real camera/phone files the same way.

## License

MIT — see [LICENSE](LICENSE). Developer: **Zeraig Amine**.
