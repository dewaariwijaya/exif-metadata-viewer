# exif-metadata-viewer

See — and strip — the hidden metadata in your photos, in one command.
A photo from a phone or camera carries more than pixels: the camera model,
the exact date and time, and often GPS coordinates precise enough to find
the house it was taken in. This tool reads that metadata from JPEG, PNG
and TIFF files, explains in plain English what each field reveals about
you, and can write a stripped copy with the metadata removed — so you can
share a photo without sharing where and when it was taken.

Everything runs locally. The tool never uploads anything and never
connects to the network; it only reads files you point it at.

## Usage

No installation needed — Python 3.8+ standard library only.

```sh
# Inspect a photo
python3 exif_metadata_viewer.py photo.jpg

# Inspect, then write a stripped copy (photo.stripped.jpg)
python3 exif_metadata_viewer.py photo.jpg --strip

# Choose where the stripped copy goes
python3 exif_metadata_viewer.py photo.jpg --strip --out clean.jpg

# Machine-readable output
python3 exif_metadata_viewer.py photo.jpg --json

# Offline demos (no photo needed)
python3 exif_metadata_viewer.py --sample        # JPEG with EXIF + GPS
python3 exif_metadata_viewer.py --sample-png    # PNG with text chunks + EXIF
python3 exif_metadata_viewer.py --sample-clean  # JPEG with no metadata
```

Exit codes: `0` = no sensitive metadata found, `1` = sensitive metadata
found, `2` = usage / input error — so you can wire it into a script that
refuses to upload photos that still carry GPS data.

## What it reads

- **JPEG** — the EXIF segment (APP1): camera make/model, software,
  dates, serial numbers, and the GPS IFD (latitude, longitude, altitude,
  date/time stamp). It also reports XMP and Photoshop segments.
- **PNG** — `tEXt` / `zTXt` / `iTXt` text chunks (author, comment,
  software…), the `tIME` modification time, and the `eXIf` chunk, which
  is parsed the same way as JPEG EXIF.
- **TIFF** — the raw TIFF/EXIF tag directory directly (view only;
  `--strip` is not supported for TIFF, because rewriting a TIFF safely
  needs an image library).

## What it strips

`--strip` writes a new file with the metadata segments removed and the
image data byte-identical — the photo itself is untouched, only the
hidden data goes. For JPEG it drops the EXIF, XMP and Photoshop APP
segments; for PNG it drops `tEXt`, `zTXt`, `iTXt`, `eXIf` and `tIME`
chunks. After writing, it re-reads the stripped copy and verifies that
no sensitive metadata survived; if any did, it says so and exits `1`.

## Example run

```text
$ python3 exif_metadata_viewer.py --sample
EXIF metadata viewer — report
========================================
File: sample.jpg (JPEG, 1192 bytes)
Verdict: SENSITIVE METADATA FOUND

Metadata items found: 20 (19 EXIF tags, 1 metadata segment)
GPS location: 35.689533, 139.691700
  (paste into a map to see the exact spot — this is the riskiest field in a photo)

EXIF tags:
  [IFD0] Make: Canon
  [IFD0] Model: Canon EOS R6
  [IFD0] Software: Adobe Lightroom
  [IFD0] DateTime: 2026:12:07 23:10:05
  [Exif] DateTimeOriginal: 2026:12:07 23:10:05
  [Exif] LensModel: EF 24-70mm f/2.8
  [Exif] BodySerialNumber: SN12345678
  [GPS] GPSLatitude: 35° 41' 22.32"
  [GPS] GPSLongitude: 139° 41' 30.12"
  [GPS] GPSAltitude: 12
  [GPS] GPSDateStamp: 2026:12:07
  [GPS] GPSTimeStamp: 23:10:05
  ...

What this reveals about you:
  - [HIGH] GPSLatitude: GPS coordinates — reveals the exact place the
    photo was taken, often to within a few metres
  - [HIGH] GPSLongitude: GPS coordinates — reveals the exact place the
    photo was taken, often to within a few metres
  - [MEDIUM] DateTimeOriginal: when the photo was taken — reveals your
    schedule and movements when combined with GPS
  - [MEDIUM] BodySerialNumber: camera serial number — identifies your
    specific camera across photos
  - [LOW] Make: camera brand — identifies the device family
  ...

Recommendation: strip the metadata before sharing this photo — run with --strip.
```

```text
$ python3 exif_metadata_viewer.py --sample --strip --out clean.jpg
Stripped 1 metadata segment (514 bytes) from sample.jpg
  - removed APP1 (EXIF) (514 bytes)
Wrote clean.jpg (678 bytes, was 1192 bytes)
Verified: the stripped copy has no sensitive metadata left.
```

The bundled clean sample (`--sample-clean`) shows the other side: the
same photo with no metadata at all — verdict `CLEAN`, exit code `0`.

## A note on the sample photos

The bundled samples are tiny synthetic images made for this tool (a
64×48 red JPEG, a 64×48 blue PNG). Their metadata is invented — a Canon
EOS R6 in Tokyo on 2026-12-07 — and the GPS coordinates point at
Shinjuku, Tokyo. The same files live in `samples/` so you can inspect
them with any other EXIF reader and compare.

## Authorised use only

Use this tool only on photos you own or are authorised to inspect.
Reading or stripping metadata from someone else's photos without
permission is not authorised use. Stripping metadata does not make a
photo anonymous on its own: the image itself can still identify people
and places, and a photo you did not take may carry someone else's
copyright — this tool changes neither of those things.
