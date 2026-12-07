#!/usr/bin/env python3
"""exif-metadata-viewer — see (and strip) the hidden metadata in your photos.

Photos from a phone or camera carry more than pixels: the camera model, the
exact date and time, and often GPS coordinates precise enough to find the
house the photo was taken in. This tool reads that metadata from JPEG, PNG
and TIFF files, explains in plain English what each field reveals about
you, and can write a stripped copy with the metadata removed — so you can
share a photo without sharing where and when it was taken.

Everything runs locally. The tool never uploads anything and never connects
to the network; it only reads files you point it at.

Usage:
    python3 exif_metadata_viewer.py photo.jpg
    python3 exif_metadata_viewer.py photo.jpg --strip
    python3 exif_metadata_viewer.py photo.jpg --strip --out clean.jpg
    python3 exif_metadata_viewer.py photo.jpg --json
    python3 exif_metadata_viewer.py --sample        # bundled photo with EXIF
    python3 exif_metadata_viewer.py --sample-png    # bundled PNG with text chunks
    python3 exif_metadata_viewer.py --sample-clean  # bundled photo, no metadata

Exit codes: 0 = no sensitive metadata found, 1 = sensitive metadata found,
2 = usage / input error.
"""

import argparse
import base64
import json
import struct
import sys
import zlib
from datetime import datetime

VERSION = "1.0.0"

# ---------------------------------------------------------------------------
# Tag names and what each field reveals (plain English)
# ---------------------------------------------------------------------------

# IFD0 tags
IFD0_TAGS = {
    0x010E: "ImageDescription",
    0x010F: "Make",
    0x0110: "Model",
    0x0112: "Orientation",
    0x0131: "Software",
    0x0132: "DateTime",
    0x013B: "Artist",
    0x013C: "HostComputer",
    0x0213: "YCbCrPositioning",
    0x8298: "Copyright",
    0x8769: "ExifIFD",
    0x8825: "GPSInfo",
    0xA431: "BodySerialNumber",
    0xA434: "LensModel",
    0xA435: "LensSerialNumber",
}

# Exif IFD tags
EXIF_TAGS = {
    0x829A: "ExposureTime",
    0x829D: "FNumber",
    0x8822: "ExposureProgram",
    0x8827: "ISOSpeedRatings",
    0x9000: "ExifVersion",
    0x9003: "DateTimeOriginal",
    0x9004: "DateTimeDigitized",
    0x9101: "ComponentsConfiguration",
    0x9201: "ShutterSpeedValue",
    0x9202: "ApertureValue",
    0x9204: "ExposureBiasValue",
    0x9205: "MaxApertureValue",
    0x9207: "MeteringMode",
    0x9208: "LightSource",
    0x9209: "Flash",
    0x920A: "FocalLength",
    0xA000: "FlashpixVersion",
    0xA001: "ColorSpace",
    0xA002: "PixelXDimension",
    0xA003: "PixelYDimension",
    0xA217: "SensingMethod",
    0xA401: "CustomRendered",
    0xA402: "ExposureMode",
    0xA403: "WhiteBalance",
    0xA404: "DigitalZoomRatio",
    0xA405: "FocalLengthIn35mmFilm",
    0xA406: "SceneCaptureType",
    0xA430: "OwnerName",
    0xA431: "BodySerialNumber",
    0xA432: "LensSpecification",
    0xA433: "LensMake",
    0xA434: "LensModel",
    0xA435: "LensSerialNumber",
}

# GPS IFD tags
GPS_TAGS = {
    0x0000: "GPSVersionID",
    0x0001: "GPSLatitudeRef",
    0x0002: "GPSLatitude",
    0x0003: "GPSLongitudeRef",
    0x0004: "GPSLongitude",
    0x0005: "GPSAltitudeRef",
    0x0006: "GPSAltitude",
    0x0007: "GPSTimeStamp",
    0x0008: "GPSSatellites",
    0x0009: "GPSStatus",
    0x000A: "GPSMeasureMode",
    0x000B: "GPSDOP",
    0x000C: "GPSSpeedRef",
    0x000D: "GPSSpeed",
    0x001D: "GPSDateStamp",
    0x001F: "GPSDestDistanceRef",
}

# Sensitivity: which tags are worth warning about, and why.
SENSITIVE = {
    "GPSLatitude": ("high", "GPS coordinates — reveals the exact place the "
                    "photo was taken, often to within a few metres"),
    "GPSLongitude": ("high", "GPS coordinates — reveals the exact place the "
                     "photo was taken, often to within a few metres"),
    "GPSAltitude": ("medium", "GPS altitude — part of the location record"),
    "GPSDateStamp": ("medium", "GPS date — when and where, together"),
    "GPSTimeStamp": ("medium", "GPS time — when and where, together"),
    "DateTimeOriginal": ("medium", "when the photo was taken — reveals your "
                         "schedule and movements when combined with GPS"),
    "DateTimeDigitized": ("medium", "when the photo was taken"),
    "DateTime": ("medium", "when the photo was last edited/saved"),
    "BodySerialNumber": ("medium", "camera serial number — identifies your "
                         "specific camera across photos"),
    "LensSerialNumber": ("medium", "lens serial number — identifies your "
                         "specific lens across photos"),
    "OwnerName": ("medium", "owner name stored in the camera"),
    "Artist": ("medium", "photographer name stored in the file"),
    "Make": ("low", "camera brand — identifies the device family"),
    "Model": ("low", "camera model — identifies the device family"),
    "Software": ("low", "software that processed the photo"),
    "LensModel": ("low", "lens model"),
}

TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 4, 9: 8,
              10: 4, 11: 8, 12: 4}


def plural(n, word):
    """Return '1 tag' / '3 tags' with correct singular/plural."""
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def rational_to_float(pair):
    """(numerator, denominator) -> float, guarding against division by zero."""
    num, den = pair
    return num / den if den else 0.0


def dms_to_decimal(dms, ref):
    """GPS degrees/minutes/seconds rationals + hemisphere ref -> decimal."""
    degrees = (rational_to_float(dms[0]) + rational_to_float(dms[1]) / 60.0
               + rational_to_float(dms[2]) / 3600.0)
    if ref in ("S", "W"):
        degrees = -degrees
    return degrees


def parse_tiff(data):
    """Parse a TIFF/EXIF blob. Returns a list of tag dicts.

    Handles both byte orders; follows the Exif IFD and GPS IFD pointers.
    Malformed blobs return the tags parsed so far, never raise.
    """
    tags = []
    if len(data) < 8:
        return tags
    if data[:2] == b"II":
        endian = "<"
    elif data[:2] == b"MM":
        endian = ">"
    else:
        return tags
    if struct.unpack(endian + "H", data[2:4])[0] != 42:
        return tags
    first_ifd = struct.unpack(endian + "I", data[4:8])[0]

    def parse_ifd(offset, names, group):
        if offset <= 0 or offset + 2 > len(data):
            return None
        count = struct.unpack(endian + "H", data[offset:offset + 2])[0]
        entries = []
        next_offset = None
        for i in range(count):
            pos = offset + 2 + i * 12
            if pos + 12 > len(data):
                break
            tag, fmt, cnt = struct.unpack(endian + "HHI", data[pos:pos + 8])
            raw_field = data[pos + 8:pos + 12]
            if fmt not in TYPE_SIZES:
                continue
            total = TYPE_SIZES[fmt] * cnt
            if total <= 4:
                raw = raw_field[:total]
            else:
                value_offset = struct.unpack(endian + "I", raw_field)[0]
                if value_offset + total > len(data):
                    continue
                raw = data[value_offset:value_offset + total]
            # TIFF values are stored in the file's byte order; decode
            # rationals/shorts with the file's endianness.
            value = _decode(fmt, cnt, raw, endian)
            name = names.get(tag, f"Tag 0x{tag:04X}")
            is_pointer = tag in (0x8769, 0x8825)
            if not is_pointer:
                # IFD pointers are plumbing, not photo metadata — keep them
                # out of the reported tags (they are still followed below).
                entries.append({"group": group, "tag": name,
                                "tag_id": tag, "value": value,
                                "raw": raw})
            if is_pointer:
                entries.append({"group": group, "tag": name,
                                "tag_id": tag, "value": value,
                                "raw": raw, "pointer": True})
        end = offset + 2 + count * 12
        if end + 4 <= len(data):
            next_offset = struct.unpack(endian + "I", data[end:end + 4])[0]
        return entries, next_offset

    def _decode(fmt, cnt, raw, endian):
        if fmt == 2:
            return raw.rstrip(b"\x00").decode("ascii", errors="replace")
        if fmt == 3:
            return list(struct.unpack(endian + f"{cnt}H", raw[:2 * cnt]))
        if fmt == 4:
            return list(struct.unpack(endian + f"{cnt}I", raw[:4 * cnt]))
        if fmt == 5:
            vals = struct.unpack(endian + f"{cnt * 2}I", raw[:8 * cnt])
            return [(vals[i], vals[i + 1]) for i in range(0, len(vals), 2)]
        if fmt in (1, 7):
            return list(raw)
        if fmt == 6:
            return list(struct.unpack(endian + f"{cnt}b", raw[:cnt]))
        if fmt == 8:
            return list(struct.unpack(endian + f"{cnt}i", raw[:4 * cnt]))
        if fmt == 9:
            vals = struct.unpack(endian + f"{cnt * 2}i", raw[:8 * cnt])
            return [(vals[i], vals[i + 1]) for i in range(0, len(vals), 2)]
        if fmt == 10:
            return list(struct.unpack(endian + f"{cnt}f", raw[:4 * cnt]))
        if fmt == 11:
            return list(struct.unpack(endian + f"{cnt}d", raw[:8 * cnt]))
        return list(raw)

    parsed = parse_ifd(first_ifd, IFD0_TAGS, "IFD0")
    if not parsed:
        return tags
    ifd0, _ = parsed
    tags.extend(e for e in ifd0 if not e.get("pointer"))
    pointers = {}
    for entry in ifd0:
        if entry.get("pointer") and isinstance(entry["value"], list):
            pointers[entry["tag"]] = entry["value"][0]
    if "ExifIFD" in pointers:
        parsed = parse_ifd(pointers["ExifIFD"], EXIF_TAGS, "Exif")
        if parsed:
            tags.extend(e for e in parsed[0] if not e.get("pointer"))
    if "GPSInfo" in pointers:
        parsed = parse_ifd(pointers["GPSInfo"], GPS_TAGS, "GPS")
        if parsed:
            tags.extend(e for e in parsed[0] if not e.get("pointer"))
    return tags


def format_value(entry):
    """Render a tag value for display."""
    value = entry["value"]
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        if value and all(isinstance(v, tuple) for v in value):
            if entry["tag"] in ("GPSLatitude", "GPSLongitude"):
                deg = rational_to_float(value[0])
                minutes = rational_to_float(value[1])
                seconds = rational_to_float(value[2])
                return f"{deg:.0f}° {minutes:.0f}' {seconds:.2f}\""
            if entry["tag"] == "GPSTimeStamp":
                return ":".join(f"{rational_to_float(v):02.0f}"
                                for v in value)
            return ", ".join(
                f"{num}/{den}" if den != 1 else str(num)
                for num, den in value)
        if len(value) == 1:
            return str(value[0])
        return ", ".join(str(v) for v in value)
    return str(value)


def gps_location(tags):
    """Combine GPS tags into a decimal lat/lon pair, or None."""
    by_name = {t["tag"]: t["value"] for t in tags if t["group"] == "GPS"}
    lat = by_name.get("GPSLatitude")
    lat_ref = by_name.get("GPSLatitudeRef")
    lon = by_name.get("GPSLongitude")
    lon_ref = by_name.get("GPSLongitudeRef")
    if not (lat and lon and lat_ref and lon_ref):
        return None
    if not (isinstance(lat, list) and len(lat) == 3
            and isinstance(lon, list) and len(lon) == 3):
        return None
    try:
        return (dms_to_decimal(lat, lat_ref),
                dms_to_decimal(lon, lon_ref))
    except (TypeError, ValueError, IndexError):
        return None


# ---------------------------------------------------------------------------
# JPEG parsing / stripping
# ---------------------------------------------------------------------------

def jpeg_segments(data):
    """Yield (marker, start, end, payload_start, payload_end) for a JPEG.

    Stops at the SOS scan data (which runs to the end of the image data).
    Raises ValueError on a malformed file.
    """
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        raise ValueError("not a JPEG file (missing SOI marker)")
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            raise ValueError(f"bad marker at offset {pos}")
        marker = data[pos + 1]
        if marker == 0xD9:  # EOI
            yield marker, pos, pos + 2, pos + 2, pos + 2
            return
        if marker == 0xDA:  # SOS — scan data follows until EOI
            length = struct.unpack(">H", data[pos + 2:pos + 4])[0]
            yield marker, pos, len(data), pos + 4, pos + 2 + length
            return
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            yield marker, pos, pos + 2, pos + 2, pos + 2
            pos += 2
            continue
        length = struct.unpack(">H", data[pos + 2:pos + 4])[0]
        if length < 2 or pos + 2 + length > len(data):
            raise ValueError(f"bad segment length at offset {pos}")
        yield marker, pos, pos + 2 + length, pos + 4, pos + 2 + length
        pos += 2 + length
    raise ValueError("truncated JPEG (no EOI marker)")


def analyse_jpeg(data):
    """Return (findings, segments) for JPEG bytes."""
    findings = []
    segments = []
    exif_payload = None
    for marker, start, end, pstart, pend in jpeg_segments(data):
        segments.append((marker, start, end))
        payload = data[pstart:pend]
        if marker == 0xE1 and payload.startswith(b"Exif\x00\x00"):
            exif_payload = payload[6:]
            findings.append({"kind": "exif", "segment": "APP1 (EXIF)",
                             "bytes": len(payload),
                             "detail": "EXIF metadata segment"})
        elif marker == 0xE1 and payload.startswith(
                b"http://ns.adobe.com/xap/1.0/\x00"):
            findings.append({"kind": "xmp", "segment": "APP1 (XMP)",
                             "bytes": len(payload),
                             "detail": "XMP metadata segment (Adobe)"})
        elif marker == 0xE1 and payload.startswith(b"http://ns.adobe.com/xmp/extension/\x00"):
            findings.append({"kind": "xmp", "segment": "APP1 (XMP extension)",
                             "bytes": len(payload),
                             "detail": "XMP extension segment"})
        elif marker == 0xE0 and payload.startswith(b"JFIF\x00"):
            pass  # JFIF header — not metadata
        elif marker == 0xED and payload.startswith(b"Photoshop 3.0\x00"):
            findings.append({"kind": "photoshop", "segment": "APP13 (Photoshop IRB)",
                             "bytes": len(payload),
                             "detail": "Photoshop resource block (may hold captions, paths)"})
        elif marker == 0xEE and payload.startswith(b"Adobe\x00"):
            findings.append({"kind": "adobe", "segment": "APP14 (Adobe)",
                             "bytes": len(payload),
                             "detail": "Adobe application segment"})
    tags = parse_tiff(exif_payload) if exif_payload else []
    return findings, segments, tags


def strip_jpeg(data):
    """Return (stripped_bytes, removed_list) with metadata segments dropped."""
    # Keep the SOI marker — jpeg_segments() starts after it.
    out = bytearray(data[:2])
    removed = []
    for marker, start, end, pstart, pend in jpeg_segments(data):
        payload = data[pstart:pend]
        drop = False
        label = None
        if marker == 0xE1 and payload.startswith(b"Exif\x00\x00"):
            drop, label = True, "APP1 (EXIF)"
        elif marker == 0xE1 and payload.startswith(
                b"http://ns.adobe.com/xap/1.0/\x00"):
            drop, label = True, "APP1 (XMP)"
        elif marker == 0xE1 and payload.startswith(b"http://ns.adobe.com/xmp/extension/\x00"):
            drop, label = True, "APP1 (XMP extension)"
        elif marker == 0xED and payload.startswith(b"Photoshop 3.0\x00"):
            drop, label = True, "APP13 (Photoshop IRB)"
        if drop:
            removed.append({"segment": label, "bytes": end - start})
        else:
            out.extend(data[start:end])
    return bytes(out), removed


# ---------------------------------------------------------------------------
# PNG parsing / stripping
# ---------------------------------------------------------------------------

PNG_TEXT_CHUNKS = (b"tEXt", b"zTXt", b"iTXt")
PNG_STRIP_CHUNKS = PNG_TEXT_CHUNKS + (b"eXIf", b"tIME")


def png_chunks(data):
    """Yield (type, start, end, payload) for a PNG. Raises ValueError."""
    if len(data) < 8 or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG file (bad signature)")
    pos = 8
    while pos + 12 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        end = pos + 12 + length
        if end > len(data):
            raise ValueError(f"truncated PNG chunk {ctype!r}")
        yield ctype, pos, end, data[pos + 8:pos + 8 + length]
        pos = end
        if ctype == b"IEND":
            return
    raise ValueError("truncated PNG (no IEND chunk)")


def analyse_png(data):
    """Return (findings, tags) for PNG bytes."""
    findings = []
    tags = []
    for ctype, start, end, payload in png_chunks(data):
        if ctype == b"tEXt":
            keyword, _, text = payload.partition(b"\x00")
            findings.append({
                "kind": "text", "segment": "tEXt",
                "bytes": len(payload),
                "detail": f"{keyword.decode('latin-1', 'replace')}: "
                          f"{text.decode('latin-1', 'replace')}"})
        elif ctype == b"zTXt":
            keyword, _, rest = payload.partition(b"\x00")
            try:
                text = zlib.decompress(rest[1:]).decode("latin-1", "replace")
            except (zlib.error, IndexError):
                text = "<could not decompress>"
            findings.append({
                "kind": "text", "segment": "zTXt",
                "bytes": len(payload),
                "detail": f"{keyword.decode('latin-1', 'replace')}: {text}"})
        elif ctype == b"iTXt":
            parts = payload.split(b"\x00", 4)
            keyword = parts[0].decode("latin-1", "replace") if parts else ""
            text = parts[4].decode("utf-8", "replace") if len(parts) > 4 else ""
            findings.append({
                "kind": "text", "segment": "iTXt",
                "bytes": len(payload),
                "detail": f"{keyword}: {text}"})
        elif ctype == b"eXIf":
            findings.append({"kind": "exif", "segment": "eXIf",
                             "bytes": len(payload),
                             "detail": "embedded EXIF data"})
            tags.extend(parse_tiff(payload))
        elif ctype == b"tIME":
            if len(payload) == 7:
                year, month, day, hour, minute, second = struct.unpack(
                    ">HBBBBB", payload)
                findings.append({
                    "kind": "time", "segment": "tIME",
                    "bytes": len(payload),
                    "detail": f"last modified {year:04d}-{month:02d}-{day:02d} "
                              f"{hour:02d}:{minute:02d}:{second:02d}"})
    return findings, tags


def strip_png(data):
    """Return (stripped_bytes, removed_list) with metadata chunks dropped."""
    # Keep the 8-byte PNG signature — png_chunks() starts after it.
    out = bytearray(data[:8])
    removed = []
    for ctype, start, end, payload in png_chunks(data):
        if ctype in PNG_STRIP_CHUNKS:
            removed.append({"segment": ctype.decode("ascii"),
                            "bytes": end - start})
        else:
            out.extend(data[start:end])
    return bytes(out), removed


# ---------------------------------------------------------------------------
# Report building
# ---------------------------------------------------------------------------

def build_report(path, data, kind, findings, tags):
    """Assemble the report dict used by both text and JSON output."""
    by_name = {}
    for entry in tags:
        by_name.setdefault(entry["tag"], entry)

    location = gps_location(tags)
    sensitive = []
    for entry in tags:
        info = SENSITIVE.get(entry["tag"])
        if info:
            level, why = info
            sensitive.append({"tag": entry["tag"], "group": entry["group"],
                              "level": level, "value": format_value(entry),
                              "why": why})
    for finding in findings:
        if finding["kind"] == "text":
            keyword = finding["detail"].split(":", 1)[0].strip().lower()
            if keyword in ("author", "comment", "description", "software",
                           "creation time", "title", "artist", "copyright"):
                sensitive.append({"tag": finding["detail"].split(":", 1)[0],
                                  "group": "PNG text", "level": "medium",
                                  "value": finding["detail"],
                                  "why": "text chunk stored in the image — "
                                         "who made it, with what, and when"})
        elif finding["kind"] == "time":
            sensitive.append({"tag": "tIME", "group": "PNG",
                              "level": "low", "value": finding["detail"],
                              "why": "modification time stored in the image"})
        elif finding["kind"] in ("xmp", "photoshop", "adobe"):
            sensitive.append({"tag": finding["segment"], "group": kind,
                              "level": "medium", "value": finding["detail"],
                              "why": "extra metadata segment — may hold "
                                     "captions, edit history or file paths"})

    high = [s for s in sensitive if s["level"] == "high"]
    verdict = ("SENSITIVE METADATA FOUND" if sensitive
               else "CLEAN — no sensitive metadata")
    return {
        "tool": "exif-metadata-viewer",
        "version": VERSION,
        "file": path,
        "format": kind,
        "size_bytes": len(data),
        "verdict": verdict,
        "tags_found": len(tags) + len(findings),
        "exif_tags": len(tags),
        "other_metadata": len(findings),
        "location": ({"latitude": location[0], "longitude": location[1]}
                     if location else None),
        "tags": [{"group": e["group"], "tag": e["tag"],
                  "value": format_value(e)} for e in tags],
        "metadata_segments": findings,
        "sensitive": sensitive,
        "high_risk": len(high),
    }


def render_text(report):
    """Human-readable report."""
    lines = []
    lines.append("EXIF metadata viewer — report")
    lines.append("=" * 40)
    lines.append(f"File: {report['file']} ({report['format']}, "
                 f"{report['size_bytes']} bytes)")
    lines.append(f"Verdict: {report['verdict']}")
    lines.append("")
    lines.append(f"Metadata items found: {report['tags_found']} "
                 f"({plural(report['exif_tags'], 'EXIF tag')}, "
                 f"{plural(report['other_metadata'], 'metadata segment')})")
    if report["location"]:
        loc = report["location"]
        lines.append(f"GPS location: {loc['latitude']:.6f}, "
                     f"{loc['longitude']:.6f}")
        lines.append("  (paste into a map to see the exact spot — "
                     "this is the riskiest field in a photo)")
    lines.append("")
    if report["tags"]:
        lines.append("EXIF tags:")
        for tag in report["tags"]:
            lines.append(f"  [{tag['group']}] {tag['tag']}: {tag['value']}")
        lines.append("")
    if report["metadata_segments"]:
        lines.append("Other metadata segments:")
        for seg in report["metadata_segments"]:
            lines.append(f"  {seg['segment']}: {seg['detail']} "
                         f"({seg['bytes']} bytes)")
        lines.append("")
    if report["sensitive"]:
        lines.append("What this reveals about you:")
        for item in report["sensitive"]:
            lines.append(f"  - [{item['level'].upper()}] {item['tag']}: "
                         f"{item['why']}")
        lines.append("")
        lines.append("Recommendation: strip the metadata before sharing "
                     "this photo — run with --strip.")
    else:
        lines.append("Nothing sensitive found — safe to share as far as "
                     "metadata goes.")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Bundled samples (base64 of real files in samples/)
# ---------------------------------------------------------------------------

SAMPLE_JPEG_B64 = (
    "/9j/4QIARXhpZgAASUkqAAgAAAAHAA8BAgAGAAAAYgAAABABAgANAAAAaAAAADEBAgAQAAAAdgAAADIBAgAUAAAAhgAAABIBAwABAAAAAQAAAGmHBAABAAAAmgAAACWIBAABAAAANgEAAAAAAABDYW5vbgBDYW5vbiBFT1MgUjYAAEFkb2JlIExpZ2h0cm9vbQAyMDI2OjEyOjA3IDIzOjEwOjA1AAYAA5ACABQAAADoAAAABJACABQAAAD8AAAANKQCABEAAAAQAQAAMaQCAAsAAAAiAQAACpIFAAEAAAAuAQAAJ4gDAAEAAADIAAAAAAAAADIwMjY6MTI6MDcgMjM6MTA6MDUAMjAyNjoxMjowNyAyMzoxMDowNQBFRiAyNC03MG1tIGYvMi44AABTTjEyMzQ1Njc4AAAyAAAAAQAAAAgAAQACAAIAAABOAAAAAgAFAAMAAACcAQAAAwACAAIAAABFAAAABAAFAAMAAAC0AQAABQABAAEAAAAAAAAABgAFAAEAAADMAQAAHQACAAsAAADUAQAABwAFAAMAAADgAQAAAAAAACMAAAABAAAAKQAAAAEAAAC4CAAAZAAAAIsAAAABAAAAKQAAAAEAAADECwAAZAAAAAwAAAABAAAAMjAyNjoxMjowNwAAFwAAAAEAAAAKAAAAAQAAAAUAAAABAAAA/+AAEEpGSUYAAQEAAAEAAQAA/9sAQwAFAwQEBAMFBAQEBQUFBgcMCAcHBwcPCwsJDBEPEhIRDxERExYcFxMUGhURERghGBodHR8fHxMXIiQiHiQcHh8e/9sAQwEFBQUHBgcOCAgOHhQRFB4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4e/8AAEQgAMABAAwEiAAIRAQMRAf/EAB8AAAEFAQEBAQEBAAAAAAAAAAABAgMEBQYHCAkKC//EALUQAAIBAwMCBAMFBQQEAAABfQECAwAEEQUSITFBBhNRYQcicRQygZGhCCNCscEVUtHwJDNicoIJChYXGBkaJSYnKCkqNDU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6g4SFhoeIiYqSk5SVlpeYmZqio6Slpqeoqaqys7S1tre4ubrCw8TFxsfIycrS09TV1tfY2drh4uPk5ebn6Onq8fLz9PX29/j5+v/EAB8BAAMBAQEBAQEBAQEAAAAAAAABAgMEBQYHCAkKC//EALURAAIBAgQEAwQHBQQEAAECdwABAgMRBAUhMQYSQVEHYXETIjKBCBRCkaGxwQkjM1LwFWJy0QoWJDThJfEXGBkaJicoKSo1Njc4OTpDREVGR0hJSlNUVVZXWFlaY2RlZmdoaWpzdHV2d3h5eoKDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uLj5OXm5+jp6vLz9PX29/j5+v/aAAwDAQACEQMRAD8A8/ooor5Q/oAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigD//2Q=="
)

SAMPLE_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAEAAAAAwCAIAAAAuKetIAAAAGnRFWHRBdXRob3IAU2FtcGxlIFBob3RvZ3JhcGhlcleoB5sAAAArdEVYdENvbW1lbnQAVGVzdCBwaG90byBmb3IgZXhpZi1tZXRhZGF0YS12aWV3ZXLX2lH+AAAAHnRFWHRTb2Z0d2FyZQBTYW1wbGUgQ2FtZXJhIEFwcCAxLjAstqQ5AAAAB3RJTUUH6gwHFwoFsMDuDAAAAfhlWElmSUkqAAgAAAAHAA8BAgAGAAAAYgAAABABAgANAAAAaAAAADEBAgAQAAAAdgAAADIBAgAUAAAAhgAAABIBAwABAAAAAQAAAGmHBAABAAAAmgAAACWIBAABAAAANgEAAAAAAABDYW5vbgBDYW5vbiBFT1MgUjYAAEFkb2JlIExpZ2h0cm9vbQAyMDI2OjEyOjA3IDIzOjEwOjA1AAYAA5ACABQAAADoAAAABJACABQAAAD8AAAANKQCABEAAAAQAQAAMaQCAAsAAAAiAQAACpIFAAEAAAAuAQAAJ4gDAAEAAADIAAAAAAAAADIwMjY6MTI6MDcgMjM6MTA6MDUAMjAyNjoxMjowNyAyMzoxMDowNQBFRiAyNC03MG1tIGYvMi44AABTTjEyMzQ1Njc4AAAyAAAAAQAAAAgAAQACAAIAAABOAAAAAgAFAAMAAACcAQAAAwACAAIAAABFAAAABAAFAAMAAAC0AQAABQABAAEAAAAAAAAABgAFAAEAAADMAQAAHQACAAsAAADUAQAABwAFAAMAAADgAQAAAAAAACMAAAABAAAAKQAAAAEAAAC4CAAAZAAAAIsAAAABAAAAKQAAAAEAAADECwAAZAAAAAwAAAABAAAAMjAyNjoxMjowNwAAFwAAAAEAAAAKAAAAAQAAAAUAAAABAAAAQhudLwAAAGRJREFUeJztz1EJACAUwMAXx4hGNJYh/DiEwQLcZu3zdcMFDWhBA1rQgBY0oAUNaEEDWtCAFjSgBQ1oQQNa0IAWNKAFDWhBA1rQgBY0oAUNaEEDWtCAFjSgBQ1oQQNa0IAWPHYBiMHg8fr2nI0AAAAASUVORK5CYII="
)


def load_sample(name):
    if name == "jpeg":
        return base64.b64decode(SAMPLE_JPEG_B64), "sample.jpg"
    if name == "png":
        return base64.b64decode(SAMPLE_PNG_B64), "sample.png"
    return None, None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def detect_format(data, path):
    """JPEG / PNG / TIFF by magic bytes; falls back to the file extension."""
    if data[:2] == b"\xff\xd8":
        return "JPEG"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "PNG"
    if data[:2] in (b"II", b"MM") and len(data) >= 4 and \
            struct.unpack("<H" if data[:2] == b"II" else ">H",
                          data[2:4])[0] == 42:
        return "TIFF"
    lower = path.lower()
    if lower.endswith((".jpg", ".jpeg")):
        return "JPEG"
    if lower.endswith(".png"):
        return "PNG"
    if lower.endswith((".tif", ".tiff")):
        return "TIFF"
    return None


def analyse(data, path):
    """Analyse bytes; return (report, strip_fn) or raise ValueError."""
    kind = detect_format(data, path)
    if kind is None:
        raise ValueError("unsupported file — need a JPEG, PNG or TIFF file")
    if kind == "JPEG":
        findings, _segments, tags = analyse_jpeg(data)
        return build_report(path, data, kind, findings, tags), strip_jpeg
    if kind == "PNG":
        findings, tags = analyse_png(data)
        return build_report(path, data, kind, findings, tags), strip_png
    if kind == "TIFF":
        tags = parse_tiff(data)
        return build_report(path, data, kind, [], tags), None
    raise ValueError("unsupported file — need a JPEG, PNG or TIFF file")


def default_out_path(path):
    """photo.jpg -> photo.stripped.jpg ; photo -> photo.stripped"""
    if "." in path.rsplit("/", 1)[-1]:
        stem, _, ext = path.rpartition(".")
        return f"{stem}.stripped.{ext}"
    return path + ".stripped"


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="View (and strip) the hidden metadata in a photo — "
                    "EXIF, GPS, PNG text chunks — locally, nothing uploaded.")
    parser.add_argument("image", nargs="?",
                        help="photo to inspect (JPEG, PNG or TIFF)")
    parser.add_argument("--sample", action="store_true",
                        help="inspect the bundled sample JPEG (has EXIF + GPS)")
    parser.add_argument("--sample-png", action="store_true",
                        help="inspect the bundled sample PNG (text chunks + EXIF)")
    parser.add_argument("--sample-clean", action="store_true",
                        help="inspect the bundled sample JPEG with no metadata")
    parser.add_argument("--strip", action="store_true",
                        help="write a copy with the metadata removed "
                             "(TIFF files cannot be stripped)")
    parser.add_argument("--out", metavar="PATH",
                        help="where to write the stripped copy "
                             "(default: <name>.stripped.<ext>)")
    parser.add_argument("--json", action="store_true",
                        help="machine-readable JSON output")
    args = parser.parse_args(argv)

    samples = [args.sample, args.sample_png, args.sample_clean]
    if sum(samples) > 1:
        parser.error("pick one sample at a time")
    if any(samples) and args.image:
        parser.error("a sample and a file cannot be combined")

    if args.sample:
        data, path = load_sample("jpeg")
    elif args.sample_png:
        data, path = load_sample("png")
    elif args.sample_clean:
        # A clean JPEG is just the sample photo with its EXIF segment removed.
        raw, _ = load_sample("jpeg")
        data, _removed = strip_jpeg(raw)
        path = "sample-clean.jpg"
    else:
        if not args.image:
            parser.error("give a photo, or use --sample / --sample-png / "
                         "--sample-clean")
        path = args.image
        try:
            with open(path, "rb") as handle:
                data = handle.read()
        except OSError as exc:
            print(f"error: cannot read {path}: {exc}", file=sys.stderr)
            return 2

    try:
        report, strip_fn = analyse(data, path)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.strip:
        if strip_fn is None:
            print("error: --strip is not supported for TIFF files "
                  "(no safe way to rewrite them without an image library)",
                  file=sys.stderr)
            return 2
        out_path = args.out or default_out_path(path)
        stripped, removed = strip_fn(data)
        try:
            with open(out_path, "wb") as handle:
                handle.write(stripped)
        except OSError as exc:
            print(f"error: cannot write {out_path}: {exc}", file=sys.stderr)
            return 2
        # Verify the stripped copy really is clean.
        verify_report, _ = analyse(stripped, out_path)
        left = verify_report["sensitive"]
        print(f"Stripped {plural(len(removed), 'metadata segment')} "
              f"({sum(r['bytes'] for r in removed)} bytes) from {path}")
        for item in removed:
            print(f"  - removed {item['segment']} ({item['bytes']} bytes)")
        print(f"Wrote {out_path} ({len(stripped)} bytes, "
              f"was {len(data)} bytes)")
        if left:
            print("warning: some metadata survived the strip — "
                  f"{len(left)} sensitive items remain", file=sys.stderr)
            for item in left:
                print(f"  - still present: {item['tag']}", file=sys.stderr)
            return 1
        print("Verified: the stripped copy has no sensitive metadata left.")
        return 0

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(render_text(report), end="")
    return 1 if report["sensitive"] else 0


if __name__ == "__main__":
    sys.exit(main())
