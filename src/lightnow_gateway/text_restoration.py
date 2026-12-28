"""Bounded restoration shared by the API exchange and local browser listener."""

import re
from hashlib import sha256

TOKEN = re.compile(r"\[P2_[0-9a-f]{32}\]")
# Only a standalone, brace-delimited alias in the exact local user echo.
_BRACED_ALIAS = re.compile(r"(?<!\S)\{" + TOKEN.pattern + r"\}(?=[.,!?;:]?(?:\s|$))")
# Never interpolate into markup, links, code, templates, or structured output.
# Reject active contexts in the model's template. Original values can contain
# literal punctuation (e.g. '<' in MRZ lines and braces in personal records).
UNSAFE_TEMPLATE = re.compile(r"[<>\[\]{}\x60\\#=]")
UNSAFE_SLASH = re.compile(r"(?<! )/|/(?! )")
UNSAFE_TEXT = re.compile(r"[>\x60]|\]\s*\(|//|www\.|\b(?:data|mailto|javascript):|[\x00-\x08\x0b-\x0c\x0e-\x1f\u202a-\u202e\u2066-\u2069]", re.I)


class Restorer:
    """Hold an incomplete alias or separator. Never substitute into active content."""

    def __init__(self, originals, limit):
        self.originals = originals
        self.limit = limit
        self.pending = self.tail = self.marker = self.previous = ""
        self.digest = sha256()
        self.sensitive = False

    def matches(self, text):
        return sha256(text.encode()).digest() == self.digest.digest()

    def __call__(self, delta, final=False, *, verified_echo=False):
        self.digest.update(delta.encode())
        text = self.pending + delta
        self.pending = ""
        if not final:
            start = text.rfind("[", -len("[P2_" + "0" * 32))
            if start >= 0 and "]" not in text[start:]:
                self.pending, text = text[start:], text[:start]
            elif text.endswith("/") and (self.previous + text).endswith(" /"):
                self.pending, text = "/", text[:-1]
        # Only a literal space on each side makes a slash a separator.
        # Check the template before substituting or stripping any aliases.
        if "/" in text and UNSAFE_SLASH.search(self.previous + text):
            raise ValueError("Unsafe response")
        self.previous = text[-1:] or self.previous
        # Keep the byte cost of both delimiters. Substitute in the original text below.
        template = _BRACED_ALIAS.sub("  ", text) if verified_echo and final else text
        plain = TOKEN.sub("", template)
        if "P2_" in self.marker + plain or UNSAFE_TEMPLATE.search(plain) or UNSAFE_TEXT.search(plain):
            raise ValueError("Unsafe response")
        self.marker = (self.marker + plain)[-2:]
        size = len(plain.encode())

        def replace(match):
            nonlocal size
            original = self.originals.get(match[0])
            if original is None:
                raise ValueError("Unknown placeholder")
            size += len(original.encode())
            if size > self.limit:
                raise ValueError("Oversized expansion")
            self.sensitive = True
            return original

        restored = TOKEN.sub(replace, text)
        joined = self.tail + restored
        if size > self.limit or UNSAFE_TEXT.search(joined):
            raise ValueError("Unsafe restored text")
        self.tail = joined[-len(" javascript:"):]
        return restored
