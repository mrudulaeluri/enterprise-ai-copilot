"""Takes links, images and hidden characters out of texts that we show.

A planted text can ask the model to put a link or an image into the answer. Opening it, or only
showing the image, would send what stands in its address to somebody else. So an answer has no link
at all. The names of our own computers stay, such as the address of the customer portal, but only
the name and without anything behind it.
"""

import re
import unicodedata

REMOVED = "[link removed]"

_IMAGE = re.compile(r"!\[([^\]]*)\]\s*(?:\([^)]*\)?|\[[^\]]*\])")
_LINK = re.compile(r"\[([^\]]*)\]\s*\(([^)]*)\)?")
_REFERENCE = re.compile(r"^\s*\[[^\]]+\]:\s*\S+.*$", re.MULTILINE)
_TAG = re.compile(r"<[/!]?[a-zA-Z][^>]*>?")
_LABEL = r"[^\W_](?:[\w-]*[^\W_])?"
_HOST = rf"(?:(?:{_LABEL}\.)+[^\W\d_]{{2,24}}|\d{{1,3}}(?:\.\d{{1,3}}){{3}}|localhost)"
_ADDRESS = re.compile(
    rf"(?<![\w$])(?:(?:https?|ftp|mailto):)?(?://)?(?P<user>[\w.+%-]+(?::[^\s@/]*)?@)?"
    rf"(?P<host>{_HOST})(?P<rest>(?::\d+)?(?:[/?#][^\s<>\"']*)?)",
    re.IGNORECASE,
)
# Whatever is left of an address with one of these, for example without a full host.
_SCHEME = re.compile(r"\b(?:https?|ftp|file|data|javascript|mailto|blob):\S+", re.IGNORECASE)
_HIDDEN = ("Cc", "Cf", "Co", "Cs", "Cn")
# Wide letters and dots, which a browser reads as plain ones.
_WIDE = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)} | {0x3002: 0x2E, 0xFF61: 0x2E}
# These look like the end of a host, but are kinds of files.
_FILES = frozenset(("csv", "docx", "jpg", "json", "pdf", "png", "pptx", "txt", "xlsx", "yaml"))
_COMMON_ENDS = frozenset(("com", "net", "org", "info", "io", "co", "app", "dev", "example"))


def safe_text(text: str, company_domain: str) -> str:
    """The text without links, images, tags and characters that nobody can see.

    The domain starts with a dot and stands for itself and everything below it.
    """
    # First the hidden characters, because one of them could break up an address.
    text = "".join(c for c in text if c in "\n\t" or unicodedata.category(c) not in _HIDDEN)
    text = _IMAGE.sub(REMOVED, text.translate(_WIDE))
    text = _REFERENCE.sub(REMOVED, text)
    text = _LINK.sub(lambda match: f"{match[1]} ({match[2]})", text)
    text = _TAG.sub("", text)
    text = _ADDRESS.sub(lambda match: _address(match, company_domain.lower()), text)
    return _SCHEME.sub(REMOVED, text)


def _address(match: re.Match[str], domain: str) -> str:
    host, user, rest = match["host"].lower(), match["user"] or "", match["rest"]
    end = rest[-1] if rest and rest[-1] in ".,;)" else ""  # of the sentence, not the address
    if f".{host}".endswith(domain):
        # An e-mail address is no secret, but a password in front of a host could be one.
        return ("" if ":" in user else user) + host + end
    last = match["host"].rpartition(".")[2]
    is_plain = match[0] == match["host"]
    # A missing space, as in "at noon.The next one".
    is_sentence = host.count(".") == 1 and last[:1].isupper() and last.lower() not in _COMMON_ENDS
    if is_plain and (last in _FILES or is_sentence):
        return match[0]
    return REMOVED + end
