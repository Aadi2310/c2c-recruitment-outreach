"""Application paths and validated environment-backed settings."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from functools import lru_cache

try:
    from dotenv import load_dotenv
except ImportError:  # Keep imports usable before installing optional runtime dependencies.
    load_dotenv = None

PROJECT_ROOT = Path(__file__).resolve().parent
PATHS = SimpleNamespace(
    recruiters=PROJECT_ROOT / "recruiters.csv",
    history=PROJECT_ROOT / "email_sent_history.csv",
    suppression=PROJECT_ROOT / "suppression_list.csv",
    session=PROJECT_ROOT / "session.json",
    clients=PROJECT_ROOT / "clients", scratch=PROJECT_ROOT / "scratch",
    outbox_test=PROJECT_ROOT / "outbox_test", logs=PROJECT_ROOT / "logs",
    backups=PROJECT_ROOT / "backups", report=PROJECT_ROOT / "analytics_report.html",
)


from errors import ConfigError


_SECRETS = {"LINKEDIN_PASSWORD", "GMAIL_APP_PASSWORD", "GEMINI_API_KEY",
            "OPENROUTER_API_KEY", "GROQ_API_KEY"}


@dataclass(frozen=True)
class Settings:
    """Immutable snapshot of application configuration."""

    linkedin_email: str = ""
    linkedin_password: str = field(default="", repr=False)
    gmail_email: str = ""
    gmail_app_password: str = field(default="", repr=False)
    sender_display_name: str = ""
    admin_bcc_email: str = ""
    gemini_api_key: str = field(default="", repr=False)
    gemini_model: str = "gemini-2.0-flash"
    openrouter_api_key: str = field(default="", repr=False)
    openrouter_model: str = "meta-llama/llama-3.3-70b-instruct:free"
    groq_api_key: str = field(default="", repr=False)
    groq_model: str = "llama-3.3-70b-versatile"
    pdf_engine: str = "word"
    libreoffice_path: str = "soffice"
    followup_days: int = 7
    followup_max_age_days: int = 21
    send_delay_seconds: float = 3.0
    default_daily_limit: int = 50
    max_daily_limit: int = 400
    scrape_max_posts_per_role: int = 60
    scrape_max_scrolls: int = 25
    reply_scan_max_days: int = 45
    allow_original_resume_fallback: bool = False
    headless: bool = True
    log_level: str = "INFO"

    def __repr__(self) -> str:
        """Return a representation with all credential values masked."""
        from dataclasses import fields
        vals = []
        for f in fields(self):
            value = getattr(self, f.name)
            vals.append(f"{f.name}={'***' if f.name in {n.lower() for n in _SECRETS} and value else value!r}")
        return f"Settings({', '.join(vals)})"


def _value(name: str, default: str = "") -> str:
    value = os.getenv(name, default).strip()
    if "your_" in value.lower() or value.lower().endswith(("@example.com", "@example.org")):
        return ""
    return value


def _integer(name: str, default: int, low: int, high: int) -> int:
    raw = _value(name)
    if not raw:
        return default
    try:
        result = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} has invalid value {raw!r}; allowed range is {low}-{high}.") from exc
    if not low <= result <= high:
        raise ConfigError(f"{name} has invalid value {raw!r}; allowed range is {low}-{high}.")
    return result


def _boolean(name: str, default: bool) -> bool:
    raw = _value(name).lower()
    if not raw:
        return default
    if raw in {"true", "1", "yes"}:
        return True
    if raw in {"false", "0", "no"}:
        return False
    raise ConfigError(f"{name} has invalid value {raw!r}; allowed values are true or false.")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load and validate settings once from the project .env and process environment."""
    if load_dotenv:
        load_dotenv(PROJECT_ROOT / ".env", override=False)
    followup = _integer("FOLLOWUP_DAYS", 7, 1, 60)
    max_age = _integer("FOLLOWUP_MAX_AGE_DAYS", 21, followup, 90)
    delay_raw = _value("SEND_DELAY_SECONDS")
    try:
        delay = max(3.0, float(delay_raw)) if delay_raw else 3.0
    except ValueError as exc:
        raise ConfigError(f"SEND_DELAY_SECONDS has invalid value {delay_raw!r}; allowed range is 3-60.") from exc
    if delay > 60:
        raise ConfigError(f"SEND_DELAY_SECONDS has invalid value {delay_raw!r}; allowed range is 3-60.")
    engine = _value("PDF_ENGINE", "word").lower()
    if engine not in {"word", "libreoffice"}:
        raise ConfigError("PDF_ENGINE must be word or libreoffice.")
    level = _value("LOG_LEVEL", "INFO").upper()
    if level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
        raise ConfigError("LOG_LEVEL must be DEBUG, INFO, WARNING, or ERROR.")
    password = re.sub(r"[ -]", "", _value("GMAIL_APP_PASSWORD"))
    if password and len(password) != 16:
        raise ConfigError("GMAIL_APP_PASSWORD must contain 16 characters after removing spaces and hyphens.")
    linkedin_email = _value("LINKEDIN_EMAIL")
    gmail_email = _value("GMAIL_EMAIL")
    for name, value in (("LINKEDIN_EMAIL", linkedin_email), ("GMAIL_EMAIL", gmail_email),
                        ("ADMIN_BCC_EMAIL", _value("ADMIN_BCC_EMAIL"))):
        if value and not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[A-Za-z]{2,24}", value):
            raise ConfigError(f"{name} is not a valid email address.")
    display = _value("SENDER_DISPLAY_NAME")
    if display and (len(display) > 60 or "\r" in display or "\n" in display):
        raise ConfigError("SENDER_DISPLAY_NAME must be 1-60 characters without line breaks.")
    default_limit = _integer("DEFAULT_DAILY_LIMIT", 50, 1, 400)
    maximum_limit = _integer("MAX_DAILY_LIMIT", 400, 1, 400)
    if default_limit > maximum_limit:
        raise ConfigError("DEFAULT_DAILY_LIMIT cannot exceed MAX_DAILY_LIMIT.")
    return Settings(
        linkedin_email=linkedin_email, linkedin_password=_value("LINKEDIN_PASSWORD"),
        gmail_email=gmail_email, gmail_app_password=password,
        sender_display_name=display,
        admin_bcc_email=_value("ADMIN_BCC_EMAIL", _value("GMAIL_EMAIL")), gemini_api_key=_value("GEMINI_API_KEY"),
        gemini_model=_value("GEMINI_MODEL", "gemini-2.0-flash"),
        openrouter_api_key=_value("OPENROUTER_API_KEY"),
        openrouter_model=_value("OPENROUTER_MODEL", "meta-llama/llama-3.3-70b-instruct:free"),
        groq_api_key=_value("GROQ_API_KEY"), groq_model=_value("GROQ_MODEL", "llama-3.3-70b-versatile"),
        pdf_engine=engine, libreoffice_path=_value("LIBREOFFICE_PATH", "soffice"),
        followup_days=followup, followup_max_age_days=max_age, send_delay_seconds=delay,
        default_daily_limit=default_limit, max_daily_limit=maximum_limit,
        scrape_max_posts_per_role=_integer("SCRAPE_MAX_POSTS_PER_ROLE", 60, 5, 300),
        scrape_max_scrolls=_integer("SCRAPE_MAX_SCROLLS", 25, 1, 100),
        reply_scan_max_days=_integer("REPLY_SCAN_MAX_DAYS", 45, 7, 120),
        allow_original_resume_fallback=_boolean("ALLOW_ORIGINAL_RESUME_FALLBACK", False),
        headless=_boolean("HEADLESS", True), log_level=level,
    )


def require(*names: str) -> None:
    """Raise ConfigError listing every requested environment variable not configured."""
    if load_dotenv:
        load_dotenv(PROJECT_ROOT / ".env", override=False)
    missing = [name for name in names if not _value(name)]
    if "GMAIL_APP_PASSWORD" in names:
        cleaned = re.sub(r"[ -]", "", os.getenv("GMAIL_APP_PASSWORD", "").strip())
        if cleaned and len(cleaned) != 16:
            raise ConfigError("GMAIL_APP_PASSWORD must contain 16 characters after removing spaces and hyphens.")
    if "GMAIL_APP_PASSWORD" in missing and _value("GMAIL_APP_PASSWORD").replace(" ", "").replace("-", ""):
        missing.append("GMAIL_APP_PASSWORD (must be a 16-character App Password)")
    if missing:
        raise ConfigError("Missing configuration: " + ", ".join(missing))
