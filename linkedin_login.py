"""Visible, operator-completed LinkedIn login and read-only session validation."""
from __future__ import annotations
import json
import logging
import os
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit
from config import PATHS, get_settings
from errors import SessionExpired

logger = logging.getLogger(__name__)
SESSION_TIMEOUT_SECONDS = 300


def _logged_in(page, context=None) -> bool:
    """Recognize a signed-in LinkedIn page using its session cookie and visible UI."""
    try:
        parsed = urlsplit(page.url)
        host = (parsed.hostname or "").lower()
        path = parsed.path.lower()
    except ValueError:
        return False
    if host != "linkedin.com" and not host.endswith(".linkedin.com"):
        return False
    if any(part in path for part in ("/login", "/checkpoint", "/authwall", "/uas/", "/challenge")):
        return False
    if context is not None:
        try:
            if any(cookie.get("name") == "li_at" and cookie.get("value")
                   for cookie in context.cookies()):
                return True
        except Exception:
            # Fall through to the visible-navigation checks if cookie inspection fails.
            pass
    for selector in ("nav.global-nav", "#global-nav"):
        try:
            page.locator(selector).first.wait_for(state="visible", timeout=1000)
            return True
        except Exception:
            continue
    return False


def run_login_flow() -> bool:
    """Open a visible Chromium window and save storage state only after manual login."""
    if PATHS.session.is_file() and session_is_valid():
        print("Saved LinkedIn session is still valid; opening LinkedIn without signing in again.")
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=False)
                try:
                    context = browser.new_context(storage_state=str(PATHS.session),
                        viewport={"width": 1366, "height": 900}, locale="en-US")
                    page = context.new_page()
                    page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded")
                    if not _logged_in(page, context):
                        print("LinkedIn no longer accepts the saved session. Please sign in again.")
                        return False
                    print("LinkedIn is open with your saved session. Close the browser window when ready to return to the app.")
                    page.wait_for_event("close", timeout=0)
                    return True
                finally:
                    browser.close()
        except Exception as exc:
            logger.warning("Could not open saved LinkedIn session: %s", type(exc).__name__)
            print(f"Could not open the saved LinkedIn session: {type(exc).__name__}")
            return False
    browser = context = None
    temp: Path | None = None
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=False)
            context = browser.new_context(viewport={"width": 1366, "height": 900}, locale="en-US")
            page = context.new_page()
            page.goto("https://www.linkedin.com/login", wait_until="domcontentloaded")
            settings = get_settings()
            if settings.linkedin_email:
                page.locator("#username").fill(settings.linkedin_email)
            if settings.linkedin_password:
                page.locator("#password").fill(settings.linkedin_password)
            if settings.linkedin_email and settings.linkedin_password:
                page.locator('button[type="submit"]').click()
            print("Complete any verification in the visible browser window. The app will not solve challenges.")
            deadline = time.monotonic() + SESSION_TIMEOUT_SECONDS
            while time.monotonic() < deadline:
                if _logged_in(page, context):
                    PATHS.session.parent.mkdir(parents=True, exist_ok=True)
                    temp = PATHS.session.with_suffix(".tmp")
                    context.storage_state(path=str(temp))
                    os.replace(temp, PATHS.session)
                    print("Session saved. This LinkedIn window will stay open; close the browser window when you are ready to return to the app.")
                    # Keep Playwright alive until the operator closes the visible
                    # window. This works even when the app has no interactive stdin.
                    page.wait_for_event("close", timeout=0)
                    return True
                page.wait_for_timeout(1000)
    except Exception as exc:
        logger.warning("LinkedIn login flow stopped: %s", type(exc).__name__)
        print(f"LinkedIn login was not completed: {type(exc).__name__}")
        return False
    finally:
        if temp and temp.exists():
            try: temp.unlink()
            except OSError: pass
        if context:
            try: context.close()
            except Exception: pass
        if browser:
            try: browser.close()
            except Exception: pass
    print("LinkedIn login timed out; session file was not changed.")
    return False


def session_is_valid() -> bool:
    """Probe the saved LinkedIn session headlessly without modifying it."""
    if not PATHS.session.is_file() or PATHS.session.stat().st_size == 0: return False
    try:
        json.loads(PATHS.session.read_text(encoding="utf-8"))
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                context = browser.new_context(storage_state=str(PATHS.session), viewport={"width": 1366, "height": 900}, locale="en-US")
                page = context.new_page()
                page.goto("https://www.linkedin.com/feed/", wait_until="load", timeout=30_000)
                return _logged_in(page, context)
            finally:
                browser.close()
    except Exception as exc:
        logger.info("LinkedIn session probe failed: %s", type(exc).__name__)
        return False


def require_session() -> None:
    """Raise SessionExpired unless the saved session passes a read-only probe."""
    if not session_is_valid(): raise SessionExpired("LinkedIn session is missing or expired; run login setup.")
