"""Email, LinkedIn URL, and recruiter-name parsing helpers."""
from __future__ import annotations
import re
from urllib.parse import urlsplit, urlunsplit
from config import get_settings

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,24}")
AT_RE = re.compile(r"\s*[\[\(]\s*at\s*[\]\)]\s*", re.I)
DOT_RE = re.compile(r"\s*[\[\(]\s*dot\s*[\]\)]\s*", re.I)
_BLOCKED_LOCAL = re.compile(r"^(?:no-?reply|do-?not-?reply|donotreply|mailer-daemon|postmaster|unsubscribe|abuse|privacy|security)$", re.I)
_FILE_TLDS = {"png", "jpg", "jpeg", "gif", "webp", "svg", "pdf", "doc", "docx", "css", "js"}


def is_valid_email(value: str, *, allow_configured: bool = False) -> bool:
    """Validate a conventional email address and reject known non-contact addresses."""
    email = value.strip().lower()
    if len(email) > 254 or email.count("@") != 1 or not EMAIL_RE.fullmatch(email):
        return False
    local, domain = email.rsplit("@", 1)
    labels = domain.split(".")
    if len(local) > 64 or local.startswith(".") or local.endswith(".") or ".." in local:
        return False
    if any(not (1 <= len(label) <= 63) or label.startswith("-") or label.endswith("-") for label in labels):
        return False
    if not re.fullmatch(r"[a-z]{2,24}", labels[-1]) or labels[-1] in _FILE_TLDS:
        return False
    if (domain in {"linkedin.com", "example.com", "example.org", "sentry.io"} or _BLOCKED_LOCAL.fullmatch(local)) and not allow_configured:
        return False
    settings = get_settings()
    if allow_configured:
        return True
    blocked = {settings.gmail_email.lower(), settings.admin_bcc_email.lower()}
    try:
        from client_config import CLIENTS
        blocked.update(str(candidate.get("email", "")).lower() for candidate in CLIENTS.values())
    except ImportError:
        pass
    return email not in blocked


def extract_emails(text: str, hrefs: list[str] | None = None) -> list[str]:
    """Extract valid unique addresses from mailto links then post text, preserving order."""
    candidates: list[str] = []
    for href in hrefs or []:
        if href.lower().startswith("mailto:"):
            address = href[7:].split("?", 1)[0].strip().strip("<> ")
            candidates.append(address)
    normalized = AT_RE.sub("@", text)
    normalized = DOT_RE.sub(".", normalized)
    candidates.extend(EMAIL_RE.findall(normalized))
    result: list[str] = []
    for candidate in candidates:
        email = candidate.strip(".,;:)]> \t\r\n(").lower()
        if is_valid_email(email) and email not in result:
            result.append(email)
    return result


def canonicalize_post_url(url: str) -> str:
    """Return a stable LinkedIn activity URL or a normalized LinkedIn URL."""
    value = url.strip()
    activity = re.search(r"urn:li:activity:(\d+)|activity-(\d+)-", value, re.I)
    if activity:
        number = activity.group(1) or activity.group(2)
        return f"https://www.linkedin.com/feed/update/urn:li:activity:{number}/"
    try:
        parts = urlsplit(value)
    except ValueError:
        return ""
    if parts.scheme.lower() not in {"http", "https"} or (parts.hostname or "").lower() not in {"linkedin.com", "www.linkedin.com"}:
        return ""
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme.lower(), (parts.hostname or "").lower(), path, "", ""))


def extract_recruiter_name(anchor_text: str, href: str) -> str:
    """Extract a display name from a LinkedIn profile anchor, with URL fallback."""
    text = next((line.strip() for line in anchor_text.splitlines() if line.strip()), "")
    text = re.sub(r"(?i)view\s+.+?['’]s\s+profile", "", text)
    text = re.sub(r"(?i)(?:^|\s)(?:1st|2nd|3rd\+|-\s*(?:1st|2nd|3rd\+))(?:\s|$)", " ", text)
    text = re.sub(r"[•·]+", " ", text)
    text = re.split(r"\s+[|–—-]\s+", text, maxsplit=1)[0]
    text = " ".join(text.split())
    if 2 <= len(text) <= 60 and not re.search(r"\d|linkedin|hiring|recruiter team", text, re.I):
        return text
    match = re.search(r"/in/([^/?#]+)", href, re.I)
    if match:
        parts = match.group(1).split("-")
        if parts and len(parts[-1]) >= 6 and re.search(r"\d", parts[-1]):
            parts.pop()
        fallback = " ".join(part for part in parts if part).replace("_", " ").title()
        if 2 <= len(fallback) <= 60:
            return fallback
    return "Hiring Manager"
