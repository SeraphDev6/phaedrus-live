"""Who we may call, and whether a lesson may start. No vendor code."""

from __future__ import annotations

import re

# US and Canada share +1. Callbacks go nowhere else (SPEC section 9).
_NANP = re.compile(r"^\+1[2-9]\d{9}$")


def can_call_back(phone: str) -> bool:
    """True for a real US or Canada number. Hidden and foreign numbers are False."""
    return bool(_NANP.match(phone or ""))


def can_start_lesson(*, payments_enabled: bool) -> bool:
    """The one place a lesson is allowed or refused (SPEC section 10).

    Payments are stubbed, so every lesson is free.
    """
    return True
