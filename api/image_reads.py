"""Locally approved, bounded image reads. No arbitrary URL or browser proxy."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import stat
import shutil
import struct
import subprocess
import threading
import time
import zlib

ENTITY = re.compile(r"(?:camera|image)\.[a-z0-9_]{1,128}")
DASHBOARD = re.compile(r"[a-z0-9][a-z0-9_-]{0,127}")
LOCAL = re.compile(r"/local/(?:[A-Za-z0-9_-][A-Za-z0-9_.-]*/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*\.(?i:jpg|jpeg|png)")
UPLOAD = re.compile(r"/api/image/serve/[a-f0-9]{32}/(?:original|(?:256|512|1024|2048)x(?:256|512|1024|2048))")
MAX_INPUT = 8 * 1024 * 1024
MAX_JPEG = 700 * 1024  # base64 + MCP envelope fits existing 1 MiB budget
MAX_PIXELS = 16_000_000
MAX_EDGE = 1280
MAX_POLICY = 64 * 1024
SNAPSHOT_MAX_AGE = 900
SLOTS = threading.BoundedSemaphore(2)
_monotonic = time.monotonic


class ImageReadError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def valid_asset(value):
    return isinstance(value, str) and len(value) <= 512 and bool(LOCAL.fullmatch(value) or UPLOAD.fullmatch(value))


def validate_policy(data):
    validators = {
        "entities": lambda v: isinstance(v, str) and ENTITY.fullmatch(v),
        "dashboards": lambda v: isinstance(v, str) and DASHBOARD.fullmatch(v),
        "screenshots": lambda v: isinstance(v, str) and DASHBOARD.fullmatch(v),
        "assets": valid_asset,
    }
    if not isinstance(data, dict) or set(data) - set(validators):
        raise ImageReadError(503, "Invalid local image policy")
    result = {}
    for key, check in validators.items():
        items = data.get(key, [])
        if not isinstance(items, list) or len(items) > 256 or any(not check(v) for v in items):
            raise ImageReadError(503, "Invalid local image policy")
        if len(set(items)) != len(items):
            raise ImageReadError(503, "Duplicate local image policy entries")
        result[key] = sorted(items)
    return result


def _bounded_file(base: Path, parts, limit, *, private=False):
    """Traverse directory descriptors; reject symlinks, special files and swaps."""
    fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        leaf = os.open(parts[-1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
        with os.fdopen(leaf, "rb") as stream:
            before = os.fstat(stream.fileno())
            if (not stat.S_ISREG(before.st_mode) or before.st_size > limit
                    or (private and before.st_mode & 0o077)):
                raise ImageReadError(403, "Unsafe or oversized local image file/policy")
            data = stream.read(limit + 1)
            after = os.fstat(stream.fileno())
            if len(data) > limit or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                    after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise ImageReadError(409, "Local image file/policy changed or exceeded its limit")
            return data
    finally:
        os.close(fd)


def read_policy(path):
    try:
        raw = _bounded_file(path.parent, [path.name], MAX_POLICY, private=True)
    except FileNotFoundError:
        return validate_policy({})
    except OSError:
        raise ImageReadError(403, "Local image policy unavailable or unsafe") from None
    try:
        def unique(pairs):
            obj = {}
            for key, value in pairs:
                if key in obj:
                    raise ValueError("duplicate key")
                obj[key] = value
            return obj
        return validate_policy(json.loads(raw, object_pairs_hook=unique))
    except (ValueError, RecursionError):
        raise ImageReadError(503, "Invalid local image policy") from None


def local_image(config_root, asset):
    if not LOCAL.fullmatch(asset) or not valid_asset(asset):
        raise ImageReadError(403, "Unsupported local image path")
    try:
        raw = _bounded_file(config_root, ["www", *asset.removeprefix("/local/").split("/")], MAX_INPUT)
    except FileNotFoundError:
        raise ImageReadError(404, "Local dashboard image not found") from None
    except OSError:
        raise ImageReadError(403, "Local dashboard image unavailable or unsafe") from None
    mime = "image/png" if asset.lower().endswith(".png") else "image/jpeg"
    return raw, mime


def upstream_image(client, ha_url, path):
    # Paths can only be constructed from exact entity IDs or reviewed upload
    # paths. Never forward URL/query/headers supplied by the MCP caller.
    import httpx

    if not (re.fullmatch(r"/api/(?:camera_proxy/camera|image_proxy/image)\.[a-z0-9_]{1,128}", path)
            or UPLOAD.fullmatch(path)):
        raise ImageReadError(403, "Unsupported HA image endpoint")
    deadline = _monotonic() + 20
    try:
        with client.stream("GET", ha_url + path, headers={"Accept": "image/jpeg, image/png",
                           "Accept-Encoding": "identity"}, timeout=httpx.Timeout(5.0, connect=5.0),
                           follow_redirects=False) as response:
            if response.status_code in (401, 403, 404):
                raise ImageReadError(response.status_code, "HA image unavailable or not authorized")
            if response.status_code != 200:
                raise ImageReadError(502, "HA image endpoint did not return a still image")
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise ImageReadError(502, "Encoded upstream image rejected")
            mime = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if mime not in {"image/jpeg", "image/png"}:
                raise ImageReadError(415, "Only JPEG and PNG still images are supported")
            length = response.headers.get("content-length")
            if length is not None and (not re.fullmatch(r"[0-9]{1,10}", length) or int(length) > MAX_INPUT):
                raise ImageReadError(413, "Upstream image exceeds input limit")
            data = bytearray()
            for chunk in response.iter_raw():
                if _monotonic() > deadline:
                    raise ImageReadError(504, "Image read deadline exceeded")
                if len(data) + len(chunk) > MAX_INPUT:
                    raise ImageReadError(413, "Upstream image exceeds input limit")
                data.extend(chunk)
            if _monotonic() > deadline:
                raise ImageReadError(504, "Image read deadline exceeded")
            return bytes(data), mime
    except httpx.TimeoutException:
        raise ImageReadError(504, "HA image read timed out") from None
    except httpx.HTTPError:
        # Never pass URLs, responses or request credentials to the caller.
        raise ImageReadError(502, "HA image transport failed") from None


def _image_dimensions(raw, expected):
    """Bound and check container headers before invoking the platform decoder."""
    if expected == "JPEG":
        if not raw.startswith(b"\xff\xd8") or not raw.endswith(b"\xff\xd9"):
            raise ImageReadError(415, "Invalid JPEG")
        pos = 2
        dimensions = None
        while pos < len(raw) - 2:
            if raw[pos] != 255:
                break
            while pos < len(raw) and raw[pos] == 255:
                pos += 1
            if pos >= len(raw):
                break
            marker = raw[pos]; pos += 1
            if marker == 0xDA:
                break
            if marker in {0x01, *range(0xD0, 0xD9)}:
                continue
            if pos + 2 > len(raw):
                break
            size = int.from_bytes(raw[pos:pos+2], "big")
            if size < 2 or pos + size > len(raw):
                break
            if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
                if size < 8:
                    break
                dimensions = (int.from_bytes(raw[pos+5:pos+7], "big"), int.from_bytes(raw[pos+3:pos+5], "big"))
            pos += size
        if dimensions is None:
            raise ImageReadError(415, "Invalid JPEG dimensions")
        width, height = dimensions
    elif expected == "PNG":
        if not raw.startswith(b"\x89PNG\r\n\x1a\n") or len(raw) < 33 or raw[8:16] != b"\x00\x00\x00\rIHDR":
            raise ImageReadError(415, "Invalid PNG")
        width, height = struct.unpack_from(">II", raw, 16)
        _check_dimensions(width, height)
        pos = 8
        chunks = 0
        data_seen = False
        while pos + 12 <= len(raw):
            length = int.from_bytes(raw[pos:pos+4], "big")
            end = pos + 12 + length
            chunks += 1
            if end > len(raw) or chunks > 4096:
                break
            kind = raw[pos+4:pos+8]
            if zlib.crc32(memoryview(raw)[pos+4:end-4]) != int.from_bytes(raw[end-4:end], "big"):
                raise ImageReadError(415, "Invalid PNG checksum")
            if kind in {b"acTL", b"fcTL", b"fdAT"}:
                raise ImageReadError(413, "Animated images are not supported")
            if kind == b"IDAT":
                data_seen = True
            if kind == b"IEND" and length == 0 and end == len(raw) and data_seen:
                return width, height
            pos = end
        raise ImageReadError(415, "Incomplete PNG")
    elif expected == "GIF":
        if len(raw) < 14 or raw[:6] not in {b"GIF87a", b"GIF89a"} or raw[-1:] != b";":
            raise ImageReadError(415, "Invalid GIF")
        width, height = struct.unpack_from("<HH", raw, 6)
    elif expected == "WEBP":
        if len(raw) < 20 or raw[:4] != b"RIFF" or raw[8:12] != b"WEBP" or int.from_bytes(raw[4:8], "little") + 8 != len(raw):
            raise ImageReadError(415, "Invalid WebP")
        pos = 12
        width = height = 0
        while pos+8 <= len(raw):
            kind, length = raw[pos:pos+4], int.from_bytes(raw[pos+4:pos+8], "little")
            start = pos+8
            end = start+length
            if end > len(raw):
                raise ImageReadError(415, "Invalid WebP chunk")
            if kind in {b"ANIM", b"ANMF"} or (kind == b"VP8X" and length == 10 and raw[start] & 2):
                raise ImageReadError(413, "Animated images are not supported")
            if kind == b"VP8X" and length == 10:
                width, height = 1+int.from_bytes(raw[start+4:start+7], "little"), 1+int.from_bytes(raw[start+7:start+10], "little")
            elif kind == b"VP8L" and length >= 5 and raw[start] == 0x2f and not width:
                bits = int.from_bytes(raw[start+1:start+5], "little")
                width, height = (bits & 0x3fff)+1, ((bits >> 14) & 0x3fff)+1
            elif kind == b"VP8 " and length >= 10 and raw[start+3:start+6] == b"\x9d\x01\x2a" and not width:
                width, height = int.from_bytes(raw[start+6:start+8], "little") & 0x3fff, int.from_bytes(raw[start+8:start+10], "little") & 0x3fff
            pos = end + (length & 1)
        if pos != len(raw):
            raise ImageReadError(415, "Invalid WebP length")
    else:
        raise ImageReadError(415, "Unsupported image format")
    _check_dimensions(width, height)
    return width, height


def _check_dimensions(width, height):
    if width < 1 or height < 1 or width * height > MAX_PIXELS:
        raise ImageReadError(413, "Image dimensions exceed supported limits")


def _png_orientation(raw):
    """Read only the bounded TIFF orientation field from an already checked PNG chunk."""
    pos = 8
    while pos + 12 <= len(raw):
        length = int.from_bytes(raw[pos:pos+4], "big")
        end = pos+12+length
        if raw[pos+4:pos+8] == b"eXIf":
            data = memoryview(raw)[pos+8:end-4]
            endian = bytes(data[:2])
            if len(data) < 8 or endian not in {b"II", b"MM"}:
                return 1
            byteorder = "little" if endian == b"II" else "big"
            def number(offset, size):
                return int.from_bytes(data[offset:offset+size], byteorder)
            if number(2, 2) != 42:
                return 1
            offset = number(4, 4)
            if offset < 8 or offset+2 > len(data):
                return 1
            count = number(offset, 2)
            if count > 1024 or offset+2+count*12 > len(data):
                return 1
            for index in range(count):
                entry = offset+2+index*12
                if number(entry, 2) == 274 and number(entry+2, 2) == 3 and number(entry+4, 4) == 1:
                    orientation = number(entry+8, 2)
                    return orientation if 1 <= orientation <= 8 else 1
            return 1
        pos = end
    return 1


_PNG_ORIENTATION_FILTERS = {1: "", 2: "hflip,", 3: "hflip,vflip,", 4: "vflip,",
                            5: "transpose=clock,hflip,", 6: "transpose=clock,",
                            7: "transpose=clock,vflip,", 8: "transpose=cclock,"}


_DECODERS = {"JPEG": ("jpeg_pipe", "mjpeg"), "PNG": ("png_pipe", "png"),
             "GIF": ("gif", "gif"), "WEBP": ("webp_pipe", "webp")}
_DECODER_SLOTS = threading.BoundedSemaphore(2)


def _ffmpeg_image(raw, expected, *, edge=None, quality=3, timeout=8):
    """Fixed local FFmpeg process, stdin/stdout only, no URL or user options."""
    demux, codec = _DECODERS[expected]
    executable = shutil.which("ffmpeg")
    if executable is None:
        raise ImageReadError(503, "Home Assistant FFmpeg is unavailable")
    args = [executable, "-nostdin", "-hide_banner", "-v", "error", "-xerror",
            "-max_alloc", "67108864", "-filter_threads", "1", "-filter_complex_threads", "1",
            "-protocol_whitelist", "pipe", "-f", demux, "-c:v", codec,
            "-max_pixels", str(MAX_PIXELS), "-threads", "1", "-err_detect", "crccheck+explode"]
    if expected == "GIF":
        args += ["-ignore_loop", "1"]
    if expected == "PNG":
        args += ["-noautorotate"]
    args += ["-i", "pipe:0", "-an", "-sn", "-dn", "-map_metadata", "-1",
             "-fps_mode", "passthrough", "-frames:v", "2"]
    if edge is None:
        args += ["-map", "0:v:0", "-f", "null", "-"]
    else:
        # Composite transparency on white and preserve aspect ratio and EXIF rotation.
        orientation = _PNG_ORIENTATION_FILTERS[_png_orientation(raw)] if expected == "PNG" else ""
        filters = (f"[0:v]{orientation}scale=w='min(iw,{edge})':h='min(ih,{edge})':force_original_aspect_ratio=decrease:flags=lanczos,"
                   "setsar=1,format=rgba,split[fg][bg];[bg]lutrgb=r=255:g=255:b=255:a=255[white];"
                   "[white][fg]overlay=format=rgb,sidedata=mode=delete,format=yuvj444p[out]")
        args += ["-filter_complex", filters, "-map", "[out]", "-c:v", "mjpeg", "-threads", "1",
                 "-q:v", str(quality), "-f", "image2pipe", "pipe:1"]
    args += ["-progress", "pipe:2", "-nostats"]
    if not _DECODER_SLOTS.acquire(blocking=False):
        raise ImageReadError(429, "Image decoder is busy")
    try:
        try:
            result = subprocess.run(args, input=raw, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    timeout=timeout, check=False, env={"PATH": os.defpath, "LC_ALL": "C"})
        except FileNotFoundError:
            raise ImageReadError(503, "Home Assistant FFmpeg is unavailable") from None
        except subprocess.TimeoutExpired:
            raise ImageReadError(504, "Image decoding timed out") from None
        except OSError:
            raise ImageReadError(503, "Image decoder unavailable") from None
    finally:
        _DECODER_SLOTS.release()
    if result.returncode or b"progress=end" not in result.stderr:
        raise ImageReadError(415, "Invalid or corrupt image")
    frames = re.findall(rb"(?m)^frame=\s*(\d+)$", result.stderr)
    if not frames or int(frames[-1]) == 0:
        raise ImageReadError(415, "Image did not decode")
    if int(frames[-1]) != 1:
        raise ImageReadError(413, "Animated images are not supported")
    return result.stdout


def validate_static_image(raw, expected):
    if not raw or len(raw) > MAX_INPUT:
        raise ImageReadError(415, "Invalid or unsupported image")
    _image_dimensions(raw, expected)
    _ffmpeg_image(raw, expected)


def normalize(raw, mime, *, max_edge=MAX_EDGE):
    """Decode only JPEG/PNG using Home Assistant's local FFmpeg, with bounded output."""
    expected = {"image/jpeg": "JPEG", "image/png": "PNG"}.get(mime)
    if not expected or not raw or len(raw) > MAX_INPUT or type(max_edge) is not int or not 1 <= max_edge <= 2560:
        raise ImageReadError(415, "Invalid or unsupported image")
    _image_dimensions(raw, expected)
    deadline = _monotonic() + 20
    edge = max_edge
    for _ in range(5):
        for quality in (3, 6, 10):
            remaining = deadline - _monotonic()
            if remaining <= 0:
                raise ImageReadError(504, "Image decoding timed out")
            encoded = _ffmpeg_image(raw, expected, edge=edge, quality=quality, timeout=min(remaining, 8))
            width, height = _image_dimensions(encoded, "JPEG")
            if max(width, height) > edge:
                raise ImageReadError(415, "Decoded image exceeded its size limit")
            if len(encoded) <= MAX_JPEG:
                return {"mime_type": "image/jpeg", "data": base64.b64encode(encoded).decode("ascii"),
                        "width": width, "height": height, "bytes": len(encoded)}
        edge = max(1, edge * 3 // 4)
    raise ImageReadError(413, "Image cannot fit the MCP response limit")


def dashboard_sources(config, policy):
    """Inspect literal references in native picture cards only; no templates/URLs."""
    rows = []
    stack = [(config, "", 0)]
    visited = 0
    truncated = False
    while stack:
        value, pointer, depth = stack.pop()
        visited += 1
        if visited > 10000 or len(rows) >= 128:
            truncated = True
            break
        if depth > 30:
            truncated = True
            continue
        if isinstance(value, dict):
            if value.get("type") in ("picture", "picture-entity", "picture-glance", "picture-elements"):
                fields = ["camera_image", "image"]
                if value.get("type") == "picture-entity":
                    fields.append("entity")
                for field in fields:
                    ref = value.get(field)
                    if isinstance(ref, str):
                        if ENTITY.fullmatch(ref) and field in {"camera_image", "entity"}:
                            kind, allowed = "entity", ref in policy["entities"]
                        elif field == "image" and valid_asset(ref):
                            kind, allowed = "asset", ref in policy["assets"]
                        elif field != "entity":
                            kind, allowed = "unsupported", False
                        else:
                            continue
                        entry = {"pointer": pointer + "/" + field, "kind": kind, "allowed": allowed}
                        if allowed:
                            entry["reference"] = ref
                        rows.append(entry)
                        if len(rows) >= 128:
                            truncated = True
                            break
            # Traverse only structural dashboard/card containers, not arbitrary
            # custom data, action payloads, JavaScript, or theme definitions.
            for field in ("views", "sections", "cards", "card"):
                child = value.get(field)
                if isinstance(child, (dict, list)):
                    stack.append((child, pointer + "/" + field, depth + 1))
        elif isinstance(value, list):
            count = min(len(value), max(0, 10000 - visited - len(stack)))
            if count != len(value):
                truncated = True
            for index in reversed(range(count)):
                stack.append((value[index], pointer + "/" + str(index), depth + 1))
    return {"sources": rows, "truncated": truncated}


def capture_reference(ref, config_root, client, ha_url):
    if ENTITY.fullmatch(ref):
        domain = ref.split(".", 1)[0]
        raw, mime = upstream_image(client, ha_url, f"/api/{domain}_proxy/{ref}")
    elif LOCAL.fullmatch(ref):
        raw, mime = local_image(config_root, ref)
    else:
        raw, mime = upstream_image(client, ha_url, ref)
    return normalize(raw, mime)

def snapshot_record(path, dashboard):
    """Read an exact private, recently imported browser screenshot; no URLs."""
    if not isinstance(dashboard, str) or not DASHBOARD.fullmatch(dashboard):
        raise ImageReadError(422, "Invalid dashboard")
    try:
        raw = _bounded_file(path, ["dashboard-snapshots", dashboard + ".json"], MAX_INPUT * 2, private=True)
        record = json.loads(raw)
        if (not isinstance(record, dict) or set(record) != {"dashboard", "imported_at", "data", "mime_type"}
                or record["dashboard"] != dashboard or type(record["imported_at"]) is not int
                or not 0 <= time.time() - record["imported_at"] <= SNAPSHOT_MAX_AGE):
            raise ImageReadError(409, "Dashboard snapshot absent, invalid or expired; capture/import again")
        data = base64.b64decode(record["data"], validate=True)
        return normalize(data, record["mime_type"]), record["imported_at"]
    except FileNotFoundError:
        raise ImageReadError(404, "No imported dashboard snapshot") from None
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        if isinstance(exc, ImageReadError):
            raise
        raise ImageReadError(403, "Invalid private dashboard snapshot") from None
