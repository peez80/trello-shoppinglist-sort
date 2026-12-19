import re

_QUANTITY_UNITS = (
    r"(?:x|×|g|kg|ml|l|stk\.?|stück|packung(?:en)?|pck\.?|"
    r"dose(?:n)?|flasche(?:n)?|bund|becher|netz)"
)
_PAREN_QUANTITY_RE = re.compile(
    rf"\(\s*\d+(?:[.,]\d+)?\s*{_QUANTITY_UNITS}?\s*\)"
)
_LEADING_QUANTITY_RE = re.compile(
    rf"^\s*(?:\d+(?:[.,]\d+)?\s*{_QUANTITY_UNITS}?(?=\s|$)\s*)+"
)
_WHITESPACE_RE = re.compile(r"\s+")


def normalize_item_name(name: str) -> str:
    """Normalize a shopping checklist item name for cache matching."""
    base = _WHITESPACE_RE.sub(" ", name.strip().lower()).strip()
    cleaned = _PAREN_QUANTITY_RE.sub(" ", base)
    cleaned = _LEADING_QUANTITY_RE.sub("", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    return cleaned if cleaned else base
