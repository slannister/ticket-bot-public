"""Helpers for countdown sale_time values."""

from __future__ import annotations

import re
from datetime import datetime

DEFAULT_TIMEZONE = "+08:00"


def _format_iso(
    year: int,
    month: int,
    day: int,
    hour: int,
    minute: int,
    second: int = 0,
    timezone: str = DEFAULT_TIMEZONE,
) -> str | None:
    try:
        dt = datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None
    return f"{dt.isoformat(timespec='seconds')}{timezone}"


def parse_sale_time(text: str, *, default_year: int | None = None, timezone: str = DEFAULT_TIMEZONE) -> str | None:
    """Parse common sale-time formats into ISO 8601 for countdown mode."""
    value = text.strip()
    if not value:
        return None

    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        dt = None
    if dt is not None:
        if dt.tzinfo is None:
            return f"{dt.isoformat(timespec='seconds')}{timezone}"
        return dt.isoformat(timespec="seconds")

    # 2026年3月7日(六) 12:00 / 2026年3月7日 12:00
    chinese = re.match(
        r"^(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日"
        r"(?:\s*[\(（][^)）]*[\)）])?\s*"
        r"(\d{1,2})[：:](\d{2})(?::(\d{2}))?$",
        value,
    )
    if chinese:
        return _format_iso(
            int(chinese.group(1)),
            int(chinese.group(2)),
            int(chinese.group(3)),
            int(chinese.group(4)),
            int(chinese.group(5)),
            int(chinese.group(6) or 0),
            timezone,
        )

    # YYYY/MM/DD HH:MM or YYYY-MM-DD HH:MM
    full_date = re.match(
        r"^(\d{4})[/-](\d{1,2})[/-](\d{1,2})\s+(\d{1,2})[：:](\d{2})(?::(\d{2}))?$",
        value,
    )
    if full_date:
        return _format_iso(
            int(full_date.group(1)),
            int(full_date.group(2)),
            int(full_date.group(3)),
            int(full_date.group(4)),
            int(full_date.group(5)),
            int(full_date.group(6) or 0),
            timezone,
        )

    # MM/DD HH:MM, preserving the Telegram bot's existing auto-year behavior.
    short_date = re.match(r"^(\d{1,2})/(\d{1,2})\s+(\d{1,2})[：:](\d{2})(?::(\d{2}))?$", value)
    if short_date:
        year = default_year or datetime.now().year
        return _format_iso(
            year,
            int(short_date.group(1)),
            int(short_date.group(2)),
            int(short_date.group(3)),
            int(short_date.group(4)),
            int(short_date.group(5) or 0),
            timezone,
        )

    return None
