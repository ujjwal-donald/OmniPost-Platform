"""How X counts a post's length (docs.x.com, "Counting characters").

Latin letters and common punctuation count 1, everything else 2, a whole emoji
2, and any link 23. The same rules are in frontend/src/lib/xLength.ts; both are
checked against tests/x_length_cases.json."""
import re
import unicodedata

LINK_LENGTH = 23
# Links written without https:// that X still turns into links.
_ENDINGS = ("com|net|org|info|biz|app|dev|shop|store|online|site|io|ai|co|in|me|tv|us|uk|ca|au|de|fr|eu|ae|sg")
_LINK = re.compile(
    rf"https?://[^\s]+|(?<![@\w.\-])(?:[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?\.)+(?:{_ENDINGS})(?![\w\-])(?:/[^\s]*)?",
    re.IGNORECASE | re.ASCII)
_PIECE = "[\U0001F000-\U0001FAFF\u2190-\u2BFF\u3030\u303D\u3297\u3299\u203C\u2049\u2122\u2139]"
_EMOJI = re.compile(
    "[\U0001F1E6-\U0001F1FF]{2}"                 # flags
    "|[0-9#*]\uFE0F?\u20E3"                      # keycaps
    "|[\u00A9\u00AE]\uFE0F"
    f"|{_PIECE}\uFE0F?[\U0001F3FB-\U0001F3FF]?(?:\u200D{_PIECE}\uFE0F?[\U0001F3FB-\U0001F3FF]?)*"
    "[\U000E0020-\U000E007F]*")


def _light(ch: str) -> bool:
    c = ord(ch)
    return c <= 4351 or 8192 <= c <= 8205 or 8208 <= c <= 8223 or 8242 <= c <= 8247


def weighted_length(text: str) -> int:
    text = unicodedata.normalize("NFC", text)
    links = 0

    def drop_link(match: re.Match) -> str:
        nonlocal links
        links += 1
        # A full stop or bracket after a link is not part of it.
        # rstrip, not a regex: "[...]*$" on 60,000 brackets took half a minute.
        link = match.group()
        return link[len(link.rstrip(".,;:!?)]}'\"")):]

    text = _LINK.sub(drop_link, text)
    text, emoji = _EMOJI.subn("", text)
    return links * LINK_LENGTH + emoji * 2 + sum(1 if _light(ch) else 2 for ch in text)
