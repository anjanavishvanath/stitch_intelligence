"""NFC badge UID normalising, shared by the ingestor and the operators API.

Canonical form: uppercase hex, no separators, 8/14/20 chars (4, 7 or 10 byte ISO 14443-A
UIDs; any even length 8..20 is accepted). Matches the CHECK constraint on operators.badge_uid.
"""

import re

_SEPARATORS_RE = re.compile(r"[\s:\-]")
_BADGE_RE = re.compile(r"^(?:[0-9A-F]{2}){4,10}$")


def normalize_badge_uid(raw) -> str | None:
    """Return the canonical badge UID, or None if `raw` is missing or not a valid UID.

    Accepts the old firmware format ("04 A1 B2 C3 ") and colon/dash separated forms.
    """
    if not isinstance(raw, str):
        return None
    uid = _SEPARATORS_RE.sub("", raw).upper()
    return uid if _BADGE_RE.match(uid) else None
