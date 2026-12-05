"""How the read-aloud voice should say a few local words.

From the accessibility review by a screen-reader user (TDF, December 2026):
the voice stressed «Tolhuin» wrong and spelled out «UATID» and «CUD», which
people say as words. Only the text sent to speech changes; what is shown and
published stays as written. Pictograms (emoji) are dropped so the voice
doesn't read their names.
"""
import re

# Word as written -> how it should be read aloud.
SPOKEN_FORMS = {
    'Tolhuin': 'Tolhuín',
    'TOLHUIN': 'Tolhuín',
    'UATID': 'Uatid',
    'CUD': 'Cud',
}

_WORDS = re.compile(r'(?<![\w-])(' + '|'.join(map(re.escape, sorted(SPOKEN_FORMS, key=len, reverse=True))) + r')(?![\w-])')
_PICTOGRAMS = re.compile(
    '[\U0001F000-\U0001FAFF☀-➿⬀-⯿️‍⃣]+')


def spoken_text(text):
    """The text to send to speech synthesis."""
    text = _PICTOGRAMS.sub('', str(text or ''))
    text = _WORDS.sub(lambda match: SPOKEN_FORMS[match.group(1)], text)
    return re.sub(r'[ \t]{2,}', ' ', text).strip()
