"""Phone normalisation and fuzzy business-name matching for duplicate detection.

Kept dependency-free: Indian numbers are normalised to E.164 (+91XXXXXXXXXX), and names are
compared with trigram similarity, the same measure PostgreSQL's pg_trgm uses.
"""

import re
import unicodedata

_NON_DIGIT = re.compile(r"\D+")
_NON_WORD = re.compile(r"[^a-z0-9 ]+")
_SPACES = re.compile(r"\s+")
# Legal-form words that do not distinguish one business from another.
_NOISE_WORDS = {
    "pvt",
    "private",
    "ltd",
    "limited",
    "llp",
    "co",
    "company",
    "and",
    "the",
    "m/s",
    "ms",
}


def normalize_mobile(raw: str | None, default_country: str = "91") -> str | None:
    """E.164 form of a phone number, or None if it has too few digits to be one.

    9876543210 / 09876543210 / +91 98765-43210 / 919876543210 -> +919876543210
    """
    if not raw:
        return None
    has_plus = raw.strip().startswith("+")
    digits = _NON_DIGIT.sub("", raw)
    if not digits:
        return None
    if has_plus:
        return f"+{digits}" if 8 <= len(digits) <= 15 else None
    if digits.startswith("00"):
        digits = digits[2:]
        return f"+{digits}" if 8 <= len(digits) <= 15 else None
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10:
        return f"+{default_country}{digits}"
    if len(digits) == 12 and digits.startswith(default_country):
        return f"+{digits}"
    return f"+{digits}" if 8 <= len(digits) <= 15 else None


def normalize_name(name: str) -> str:
    """Lower-case, accents and punctuation removed, legal-form words dropped.
    "M/s Sharma Trader's Pvt. Ltd." -> "sharma traders"."""
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii").lower()
    text = text.replace("'", "").replace("&", " and ")
    text = text.replace("m/s", " ")
    text = _NON_WORD.sub(" ", text)
    words = [w for w in _SPACES.split(text) if w and w not in _NOISE_WORDS]
    return " ".join(words)


def _trigrams(text: str) -> set[str]:
    grams: set[str] = set()
    for word in text.split():
        padded = f"  {word} "
        grams.update(padded[i : i + 3] for i in range(len(padded) - 2))
    return grams


def name_similarity(a: str, b: str) -> float:
    """Trigram similarity of two business names, 0.0-1.0 (pg_trgm ``similarity``)."""
    na, nb = normalize_name(a), normalize_name(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ta, tb = _trigrams(na), _trigrams(nb)
    union = ta | tb
    return len(ta & tb) / len(union) if union else 0.0


def mask_phone(value: str | None) -> str | None:
    """Show only the last 4 digits: +919876543210 -> ******3210."""
    if not value:
        return value
    digits = _NON_DIGIT.sub("", value)
    if len(digits) < 6:
        return value
    return "*" * 6 + digits[-4:]
