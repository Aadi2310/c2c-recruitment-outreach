"""Central logging configuration with runtime credential redaction."""
from __future__ import annotations
import logging
import os
from logging.handlers import RotatingFileHandler
from config import PATHS, get_settings


class SecretRedactionFilter(logging.Filter):
    """Mask configured secret strings in the complete formatted log message."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Replace credentials in a log record, including exception text."""
        try:
            message = record.getMessage()
            for key in ("GMAIL_APP_PASSWORD", "LINKEDIN_PASSWORD", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "GROQ_API_KEY"):
                secret = os.getenv(key, "").strip()
                if secret:
                    message = message.replace(secret, "***")
                    if key == "GMAIL_APP_PASSWORD":
                        message = message.replace(secret.replace(" ", "").replace("-", ""), "***")
            record.msg, record.args = message, ()
            if record.exc_info:
                record.exc_text = record.exc_text or logging.Formatter().formatException(record.exc_info)
                for key in ("GMAIL_APP_PASSWORD", "LINKEDIN_PASSWORD", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "GROQ_API_KEY"):
                    secret = os.getenv(key, "").strip()
                    if secret:
                        record.exc_text = record.exc_text.replace(secret, "***")
                        if key == "GMAIL_APP_PASSWORD":
                            record.exc_text = record.exc_text.replace(secret.replace(" ", "").replace("-", ""), "***")
        except Exception:
            record.msg, record.args = "[log message redaction failed]", ()
        return True


def setup_logging() -> None:
    """Configure rotating UTF-8 file logs and warning-only console logs once."""
    root = logging.getLogger()
    if getattr(root, "_c2c_configured", False):
        return
    PATHS.logs.mkdir(parents=True, exist_ok=True)
    try:
        level_name = get_settings().log_level
    except Exception:
        level_name = "INFO"
    root.setLevel(getattr(logging, level_name))
    redactor = SecretRedactionFilter()
    file_handler = RotatingFileHandler(PATHS.logs / "app.log", maxBytes=2_000_000,
                                       backupCount=5, encoding="utf-8")
    file_handler.setLevel(getattr(logging, level_name))
    file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    file_handler.addFilter(redactor)
    root.addHandler(file_handler)
    try:
        from rich.logging import RichHandler
        console = RichHandler(show_path=False, markup=False)
    except ImportError:
        console = logging.StreamHandler()
    console.setLevel(logging.WARNING)
    console.addFilter(redactor)
    root.addHandler(console)
    root._c2c_configured = True
