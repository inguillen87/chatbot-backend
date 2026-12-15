"""A photo a neighbour sends on WhatsApp, kept privately for the case it belongs to.

Same discipline as voice notes: the media URL comes only from Meta's authenticated
media-ID lookup, the bytes must match Meta's size and SHA-256, and only the exact
Meta attachment host is contacted (no redirects). The image is stored in the
private attachment bucket and is only ever served through the authenticated
attachment delivery of the ticket it is linked to.
"""
from __future__ import annotations

import hashlib
import hmac
import http.client
import io
import ssl
import time

from services.tdf_meta_audio import _ID, _digest, _media_url

MAX_PHOTO_BYTES = 5 * 1024 * 1024
TOTAL_SECONDS = 25.0
MIMES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
PREFIX = "r2-private://"


class MetaPhotoError(RuntimeError):
    """Only fixed codes leave this boundary."""


def _mime(value) -> str:
    return str(value or "").split(";", 1)[0].strip().lower()


def magic_ok(data: bytes, mime: str) -> bool:
    if mime == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if mime == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if mime == "image/webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return False


def _download(url, token, *, mime, deadline):
    try:
        parsed = _media_url(url)
    except Exception:
        raise MetaPhotoError("meta_photo_media_invalid") from None
    connection = http.client.HTTPSConnection(parsed.hostname, timeout=3.0, context=ssl.create_default_context())
    try:
        connection.request("GET", parsed.path + "?" + parsed.query, headers={"Authorization": "Bearer " + token, "Accept": mime})
        response = connection.getresponse()
        if response.status != 200 or response.getheader("Content-Encoding", "identity") != "identity":
            raise MetaPhotoError("meta_photo_download_failed")
        if _mime(response.getheader("Content-Type")) != mime:
            raise MetaPhotoError("meta_photo_format_unsupported")
        body = bytearray()
        while True:
            if time.monotonic() >= deadline:
                raise MetaPhotoError("meta_photo_timeout")
            if connection.sock is not None:
                connection.sock.settimeout(min(5.0, max(0.001, deadline - time.monotonic())))
            chunk = response.read1(65536)
            if not chunk:
                break
            if len(body) + len(chunk) > MAX_PHOTO_BYTES:
                raise MetaPhotoError("meta_photo_too_large")
            body.extend(chunk)
        return bytes(body)
    except MetaPhotoError:
        raise
    except Exception:
        raise MetaPhotoError("meta_photo_download_failed") from None
    finally:
        connection.close()


def fetch_meta_photo(media_id, *, sender, timestamp, cfg, binding_loader, now, metadata_request, metadata_parser,
                     download=None) -> tuple[bytes, str]:
    """Bytes and MIME type of one inbound photo, verified against Meta's own metadata."""
    deadline = time.monotonic() + TOTAL_SECONDS
    if not isinstance(media_id, str) or not _ID.fullmatch(media_id):
        raise MetaPhotoError("meta_photo_media_invalid")
    initial = binding_loader()

    def live():
        binding = binding_loader()
        if (binding.sender != sender or binding.credential.revision != initial.credential.revision
                or not hmac.compare_digest(binding.credential.access_token, initial.credential.access_token)
                or not 0 <= now() - timestamp < 86400 or time.monotonic() >= deadline):
            raise MetaPhotoError("meta_photo_binding_invalid")
        return binding

    try:
        binding = live()
        metadata = metadata_parser(metadata_request("GET",
            "https://graph.facebook.com/" + cfg["GRAPH_VERSION"] + "/" + media_id,
            headers={"Authorization": "Bearer " + binding.credential.access_token},
            params={"phone_number_id": sender.phone_number_id},
            timeout=(3.0, 10.0), allow_redirects=False, verify=True))
        mime = _mime(metadata.get("mime_type"))
        size = metadata.get("file_size")
        if mime not in MIMES:
            raise MetaPhotoError("meta_photo_format_unsupported")
        if type(size) is not int or not 0 < size <= MAX_PHOTO_BYTES:
            raise MetaPhotoError("meta_photo_too_large" if type(size) is int and size > 0 else "meta_photo_media_invalid")
        if metadata.get("id") != media_id:
            raise MetaPhotoError("meta_photo_media_invalid")
        try:
            expected = _digest(metadata.get("sha256"))
        except Exception:
            raise MetaPhotoError("meta_photo_media_invalid") from None
        url = metadata.get("url")
        try:
            _media_url(url)  # exact Meta attachment host, whatever downloader is used
        except Exception:
            raise MetaPhotoError("meta_photo_media_invalid") from None
        binding = live()
        data = (download or _download)(url, binding.credential.access_token, mime=mime,
                                       deadline=min(deadline, time.monotonic() + 15.0))
        if (not isinstance(data, bytes) or len(data) != size
                or not hmac.compare_digest(hashlib.sha256(data).digest(), expected) or not magic_ok(data, mime)):
            raise MetaPhotoError("meta_photo_media_invalid")
        live()
        return data, mime
    except MetaPhotoError:
        raise
    except Exception:
        raise MetaPhotoError("meta_photo_unavailable") from None


def store_private_photo(tenant_slug: str, data: bytes, mime: str, *, storage=None) -> str:
    """Private reference (r2-private://…) of the stored photo."""
    if mime not in MIMES or not isinstance(data, bytes) or not 0 < len(data) <= MAX_PHOTO_BYTES or not magic_ok(data, mime):
        raise MetaPhotoError("meta_photo_media_invalid")
    try:
        if storage is None:
            from services.private_attachment_storage import private_attachment_storage
            storage = private_attachment_storage()
        key = storage.generate_key("foto" + MIMES[mime], tenant_slug)
        reference = storage.upload_file_with_key(io.BytesIO(data), key, mime)
    except Exception:
        raise MetaPhotoError("meta_photo_storage_unavailable") from None
    if not isinstance(reference, str) or not reference.startswith(PREFIX) or len(reference) > 255:
        raise MetaPhotoError("meta_photo_storage_unavailable")
    return reference
