"""
Shared token normalization for alignment and move pairing.

Everything here affects only the *comparison* strings — the text stored in
change payloads, exports, and search always keeps the original characters.

The unconditional part folds differences that are invisible or typographic:
Unicode compatibility forms (NFKC: ligatures, non-breaking spaces, full-width
forms), zero-width characters, soft hyphens, and the dash family. Case,
quote style, and number formatting stay opt-in because they can be real
differences in some documents.
"""

import re
import unicodedata

# soft hyphen, zero-width space/joiners, word joiner, BOM
_DROP = dict.fromkeys((0x00AD, 0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF), None)
# hyphen/dash family (hyphen, non-breaking hyphen, figure/en/em/horizontal bar, minus)
_DASHES = dict.fromkeys((0x2010, 0x2011, 0x2012, 0x2013, 0x2014, 0x2015, 0x2212), "-")
_QUOTES = {ord(c): "'" for c in "‘’ʼ‚‛`´"}
_QUOTES.update({ord(c): '"' for c in "“”„‟«»"})

# unambiguously grouped numbers (separator + 3-digit groups)
_EN_GROUPED = re.compile(r"^[+-]?\d{1,3}(,\d{3})+(\.\d+)?$")
_DE_GROUPED = re.compile(r"^[+-]?\d{1,3}(\.\d{3}){2,}(,\d+)?$|^[+-]?\d{1,3}(\.\d{3})+,\d+$")
# space / NBSP / thin space / apostrophe used as thousands separator
_GROUP_SEP = "[    '’]"
_SPACE_GROUPED = re.compile(r"^[+-]?\d{1,3}(" + _GROUP_SEP + r"\d{3})+([.,]\d+)?$")
# a comma with a fraction that can't be a thousands group is a decimal comma
_DECIMAL_COMMA = re.compile(r"^[+-]?\d+,(\d{1,2}|\d{4,})$")
_TRAILING_ZERO_DECIMAL = re.compile(r"^[+-]?\d+\.\d+$")
_CURRENCY = "€$£¥"  # € $ £ ¥


def norm_token(text, case_insensitive=False, fold_quotes=False, fold_numbers=False):
    t = unicodedata.normalize("NFKC", text)
    t = t.translate(_DROP).translate(_DASHES)
    if fold_quotes:
        t = t.translate(_QUOTES)
    if case_insensitive:
        t = t.lower()
    if fold_numbers:
        t = norm_number(t)
    return t


def norm_number(token):
    """
    Canonicalizes common number formats so e.g. "1,000" == "1000",
    "5.0" == "5" and "1.234,56" == "1234.56". Ambiguous forms like a bare
    "1.234" (thousands in German, decimal elsewhere) are left untouched.
    Non-numbers come back unchanged.
    """
    t = token
    prefix = suffix = ""
    while t and t[0] in _CURRENCY:
        prefix, t = prefix + t[0], t[1:]
    while t and t[-1] in _CURRENCY:
        suffix, t = t[-1] + suffix, t[:-1]

    if _EN_GROUPED.match(t):
        t = t.replace(",", "")
    elif _DE_GROUPED.match(t):
        t = t.replace(".", "").replace(",", ".")
    elif _SPACE_GROUPED.match(t):
        t = re.sub(_GROUP_SEP, "", t).replace(",", ".")
    elif _DECIMAL_COMMA.match(t):
        t = t.replace(",", ".")

    if _TRAILING_ZERO_DECIMAL.match(t):
        t = t.rstrip("0").rstrip(".")

    if not re.match(r"^[+-]?\d", t):
        return token
    return prefix + t + suffix
