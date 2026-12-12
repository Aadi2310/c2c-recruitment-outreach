"""Shared application exception hierarchy for actionable menu-level errors."""


class AppError(Exception):
    """Expected application error suitable for a concise operator message."""


class ConfigError(AppError):
    """Missing or invalid configuration."""


class DataStoreError(AppError):
    """Data could not be read or safely persisted."""


class SessionExpired(AppError):
    """LinkedIn session is missing or expired."""


class ScrapeBlocked(AppError):
    """LinkedIn showed a challenge or rate limit page."""


class ResumeError(AppError):
    """Resume could not be parsed, customized, or converted."""


class AIError(AppError):
    """All configured AI providers failed."""


class SendAbort(AppError):
    """The current mail batch must stop immediately."""
