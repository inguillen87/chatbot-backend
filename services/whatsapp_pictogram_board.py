"""A pictogram board for WhatsApp: the options of a published answer as one image.

WhatsApp lists and buttons cannot carry pictures, so for people who read with
difficulty the bot can send a board like the printed ones used in augmentative
communication: big number, pictogram and short name per option. People answer
with the number. Built only from published content; the link is signed like the
voice notes. Pictograms: Mulberry Symbols by Steve Lee, CC BY-SA 4.0 (unchanged
copies, credited on the board). Letters: Atkinson Hyperlegible Next, OFL.
"""
import hashlib
import hmac
import io
import os
import re
import threading
from collections import OrderedDict

from services.institutional_assistant_content import ContentError

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DIR = os.path.join(_HERE, "static", "pictograms")
_FONT = os.path.join(_DIR, "fonts", "AtkinsonHyperlegibleNext-Bold.ttf")
CREDIT = "Pictogramas: Mulberry Symbols, de Steve Lee (CC BY-SA 4.0)"
MAX_CHOICES = 10

BY_EMOJI = {
    "🤝": "help", "🤲": "help", "⌂": "house", "🏠": "house", "🪪": "certificate",
    "🏛": "office_block", "🏢": "office_block", "📋": "pen_and_paper", "📝": "write", "✍": "write",
    "💳": "money", "💵": "money", "📄": "paper", "🩺": "doctor", "🔌": "plug", "💼": "work",
    "🥫": "food", "📖": "read", "📚": "read", "🚐": "bus", "🚌": "bus", "🚗": "car", "🏫": "school",
    "⏳": "wait", "💬": "talk_1", "🗣": "talk_1", "🗓": "calendar", "📅": "calendar",
    "🌐": "internet", "💊": "tablets", "📱": "mobile_phone", "♿": "wheelchair", "🦽": "wheelchair",
    "🎂": "birthday_cake", "⚽": "football",
}

_LINK = ("https://api.chatboc.ar/api/public/tenants/{slug}/institutional-assistant/pictograms/"
         "whatsapp/{revision}/{node}.png?sig={sig}")
_NODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
_CACHE = OrderedDict()
_CACHE_LOCK = threading.Lock()


def split_label(label):
    """('🪪', 'Certificados: CUD y CMO') from '🪪 Certificados: CUD y CMO'."""
    parts = re.match(r"^(\S+)\s+(.+)$", label.strip()) if isinstance(label, str) else None
    if parts and not parts.group(1)[0].isalnum():
        return parts.group(1), parts.group(2)
    return None, label if isinstance(label, str) else ""


def pictogram_path(emoji):
    name = BY_EMOJI.get((emoji or "").replace("️", ""))
    return os.path.join(_DIR, name + ".png") if name else None


def _key():
    from services.institutional_assistant_audio import _audio_link_key
    return _audio_link_key()


def _signature(slug, revision, node_id):
    message = "|".join(("whatsapp-pictograms", slug, revision, node_id)).encode()
    return hmac.new(_key(), message, hashlib.sha256).hexdigest()


def _validate(revision, node_id):
    if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{64}", revision) \
            or not isinstance(node_id, str) or not _NODE.fullmatch(node_id):
        raise ContentError("knowledge_command_invalid", 400)


def signed_board_link(slug, revision, node_id):
    _validate(revision, node_id)
    return _LINK.format(slug=slug, revision=revision, node=node_id, sig=_signature(slug, revision, node_id))


def verify_board_link(slug, revision, node_id, signature):
    if not isinstance(signature, str) or not re.fullmatch(r"[0-9a-f]{64}", signature):
        return False
    _validate(revision, node_id)
    return hmac.compare_digest(signature, _signature(slug, revision, node_id))


def _wrap(draw, text, font, width):
    words, lines, line = text.split(), [], ""
    for word in words:
        trial = (line + " " + word).strip()
        if draw.textlength(trial, font=font) <= width or not line:
            line = trial
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines[:3]


def render_board(choices):
    """PNG bytes for [(code, label), ...]: two columns, number + pictogram + name."""
    from PIL import Image, ImageDraw, ImageFont

    choices = [(str(code), label) for code, label in choices][:MAX_CHOICES]
    if not choices:
        raise ContentError("knowledge_pictograms_empty", 404)
    key = hashlib.sha256(repr(choices).encode()).hexdigest()
    with _CACHE_LOCK:
        if key in _CACHE:
            return _CACHE[key]
    # Compact cells so the board reads well at phone width: pictogram and number on
    # top, the name in big letters right below (people read the picture first).
    columns, cell_w, cell_h, pad = 2, 520, 250, 16
    rows = (len(choices) + columns - 1) // columns
    width, height = columns * cell_w + pad * 3, rows * cell_h + pad * (rows + 1) + 48
    board = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(board)
    number_font = ImageFont.truetype(_FONT, 72)
    name_font = ImageFont.truetype(_FONT, 44)
    credit_font = ImageFont.truetype(_FONT, 20)
    for index, (code, label) in enumerate(choices):
        x = pad + (index % columns) * (cell_w + pad)
        y = pad + (index // columns) * (cell_h + pad)
        draw.rounded_rectangle((x, y, x + cell_w, y + cell_h), radius=22, outline="#1f2937", width=4, fill="#ffffff")
        draw.rounded_rectangle((x + 14, y + 14, x + 118, y + 118), radius=18, fill="#112d4e")
        number_box = draw.textbbox((0, 0), code, font=number_font)
        draw.text((x + 66 - (number_box[2] - number_box[0]) / 2 - number_box[0],
                   y + 66 - (number_box[3] - number_box[1]) / 2 - number_box[1]), code, font=number_font, fill="white")
        emoji, words = split_label(label)
        path = pictogram_path(emoji)
        if path and os.path.exists(path):
            picture = Image.open(path).convert("RGBA").resize((130, 130))
            board.paste(picture, (x + 140, y + 8), picture)
        for line_index, line in enumerate(_wrap(draw, words, name_font, cell_w - 32)[:2]):
            draw.text((x + 16, y + 146 + line_index * 48), line, font=name_font, fill="#111111")
    draw.text((pad, height - 38), CREDIT, font=credit_font, fill="#555555")
    output = io.BytesIO()
    board.save(output, format="PNG", optimize=True)
    data = output.getvalue()
    with _CACHE_LOCK:
        _CACHE[key] = data
        while len(_CACHE) > 64:
            _CACHE.popitem(last=False)
    return data


def public_board(tenant, revision, node_id):
    """The board for a published node's options, or ContentError."""
    from services.institutional_assistant import read_state

    _validate(revision, node_id)
    state = read_state(tenant, public=True)
    if state["revision"] != revision:
        raise ContentError("knowledge_revision_conflict", 412)
    node = state["bundle"]["nodes"].get(node_id)
    if not isinstance(node, dict):
        raise ContentError("knowledge_node_not_found", 404)
    return render_board([(choice["code"], choice["label"]) for choice in node.get("actions") or []])
