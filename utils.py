"""Small pure helpers shared by application modules."""
from __future__ import annotations
import re
import time
import unicodedata
from datetime import date, datetime
from typing import Callable, TypeVar

T = TypeVar("T")


def now() -> datetime:
    """Return current local time without timezone metadata."""
    return datetime.now().replace(tzinfo=None)


def ts(dt: datetime | None = None) -> str:
    """Format a local datetime using the application timestamp format."""
    return (dt or now()).strftime("%Y-%m-%d %H:%M:%S")


def parse_ts(value: str) -> datetime | None:
    """Parse the application's timestamp format, returning None for invalid values."""
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d %H:%M:%S")
    except (ValueError, AttributeError):
        return None


def slug(value: str, max_len: int = 40) -> str:
    """Create a lowercase ASCII slug containing only letters, digits, underscore, hyphen."""
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9_-]+", "-", ascii_value)).strip("-_")[:max_len]


def collapse_ws(value: str) -> str:
    """Collapse all whitespace runs to a single space."""
    return " ".join(value.split())


def retry(fn: Callable[[], T], attempts: int, base_delay: float, retry_on: type[BaseException] | tuple[type[BaseException], ...]) -> T:
    """Retry a callable with exponential delays for selected exception types."""
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    for attempt in range(attempts):
        try:
            return fn()
        except retry_on:
            if attempt + 1 == attempts:
                raise
            time.sleep(base_delay * (2 ** attempt))
    raise RuntimeError("unreachable")


def sanitize_header(value: str) -> str:
    """Remove CR, LF, and NUL characters from an email header value."""
    return value.replace("\r", "").replace("\n", "").replace("\x00", "").strip()


def imap_date(value: date) -> str:
    """Format an IMAP date using locale-independent English month abbreviations."""
    months = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    return f"{value.day:02d}-{months[value.month - 1]}-{value.year}"
