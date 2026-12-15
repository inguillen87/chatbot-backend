"""Photos on the Meta channel: opt-in parse, durable contract, verified download, private storage."""
import base64
import copy
import hashlib
from types import SimpleNamespace

import pytest

from services import meta_whatsapp_cloud as cloud
from services import meta_whatsapp_photo as photo
from services.meta_whatsapp_batch_admission import MetaBatchAdmissionError, _projection
from services.meta_whatsapp_outbox import MetaRuntimeError, _canonical, _inbound_reference
from tests.test_meta_whatsapp_direct_foundation import NOW, _binding, _document, _parse

JPEG = b"\xff\xd8\xff\xe0" + b"synthetic-photo" * 20


def _image_document(caption=None, mime="image/jpeg"):
    document = _document()
    message = document["entry"][0]["changes"][0]["value"]["messages"][0]
    message.pop("text")
    message["type"] = "image"
    message["image"] = {"id": "1234567890", "mime_type": mime, "sha256": hashlib.sha256(JPEG).hexdigest()}
    if caption is not None:
        message["image"]["caption"] = caption
    return document


def test_images_parse_only_where_the_caller_opts_in():
    with pytest.raises(cloud.MetaContractError):
        _parse(_image_document(), allow_sandbox_content=True)  # the TDF sandbox keeps refusing them
    event, = _parse(_image_document("  Pérdida   en la cochera "), allow_sandbox_content=True, allow_images=True)
    assert (event.content_type, event.media_id, event.media_mime_type, event.text) == ("image", "1234567890", "image/jpeg",
                                                                                      "Pérdida en la cochera")
    bare, = _parse(_image_document(), allow_sandbox_content=True, allow_images=True)
    assert bare.text is None
    with pytest.raises(cloud.MetaContractError):
        _parse(_image_document(mime="image/gif"), allow_sandbox_content=True, allow_images=True)


def test_image_projection_and_durable_input_contract():
    event, = _parse(_image_document("Foto del caño"), allow_sandbox_content=True, allow_images=True)
    payload = _projection(event, _binding(), NOW)
    assert payload["input"] == {"text": "Foto del caño", "selection": None, "location": None, "media_id": "1234567890"}
    _inbound_reference(payload, NOW)
    broken = copy.deepcopy(payload)
    broken["input"]["selection"] = "x"
    broken["reference"]["source"]["content_digest"] = _canonical(broken["input"])
    with pytest.raises(MetaRuntimeError):
        _inbound_reference(broken, NOW)


def _sender():
    return SimpleNamespace(phone_number_id="300001")


def _fetch(data=JPEG, *, mime="image/jpeg", size=None, digest=None, url="https://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=1"):
    sender = _sender()
    binding = SimpleNamespace(sender=sender, credential=SimpleNamespace(revision=1, access_token="t"))
    metadata = {"id": "1234567890", "mime_type": mime, "file_size": len(data) if size is None else size, "url": url,
                "sha256": digest or base64.b64encode(hashlib.sha256(data).digest()).decode()}
    return photo.fetch_meta_photo("1234567890", sender=sender, timestamp=NOW, cfg={"GRAPH_VERSION": "v25.0"},
                                  binding_loader=lambda: binding, now=lambda: NOW + 5,
                                  metadata_request=lambda *a, **k: metadata, metadata_parser=lambda value: value,
                                  download=lambda *a, **k: data)


def test_download_is_verified_against_meta_metadata():
    assert _fetch() == (JPEG, "image/jpeg")
    for kwargs, code in (({"mime": "image/gif"}, "meta_photo_format_unsupported"),
                         ({"size": photo.MAX_PHOTO_BYTES + 1}, "meta_photo_too_large"),
                         ({"digest": base64.b64encode(b"x" * 32).decode()}, "meta_photo_media_invalid"),
                         ({"data": b"not an image at all"}, "meta_photo_media_invalid"),
                         ({"url": "https://evil.example/x"}, "meta_photo_media_invalid")):
        with pytest.raises(photo.MetaPhotoError, match=code):
            _fetch(**kwargs)


class _Storage:
    def __init__(self):
        self.saved = {}

    def generate_key(self, filename, tenant_slug):
        return f"private-attachments/{'a' * 32}/tenants/{tenant_slug}/attachments/{'b' * 32}.jpg"

    def upload_file_with_key(self, file_obj, key, content_type):
        self.saved[key] = (file_obj.read(), content_type)
        return "r2-private://bucket/" + key


def test_photos_are_stored_privately():
    storage = _Storage()
    reference = photo.store_private_photo("edificio-demo", JPEG, "image/jpeg", storage=storage)
    assert reference.startswith("r2-private://") and list(storage.saved.values()) == [(JPEG, "image/jpeg")]
    with pytest.raises(photo.MetaPhotoError):
        photo.store_private_photo("edificio-demo", b"GIF89a", "image/jpeg", storage=storage)
