"""Interactive CLI entry point for the C2C recruitment and outreach system."""
from __future__ import annotations
import logging
import importlib.util
import os
import re
import shutil
import webbrowser
from pathlib import Path

from config import PATHS, ConfigError, get_settings
from errors import AppError, SendAbort
from logging_setup import setup_logging

logger = logging.getLogger(__name__)
MENU = """\nC2C LinkedIn Recruiter Search\n1. Search LinkedIn posts\n2. Open LinkedIn session\n3. More tools\n0. Exit\n"""
MORE_TOOLS_MENU = """\nMore C2C tools\n1. Run outreach pipeline for one candidate\n2. Review pending records / reset failed\n3. Send outreach for pending records\n4. Sync replies from Gmail\n5. Send follow-ups\n6. Run pipeline for all candidates\n7. Generate analytics report\n8. Manage suppression list\n0. Back\n"""


def _input(prompt: str) -> str:
    """Read operator input, treating EOF as a safe empty response."""
    try: return input(prompt).strip()
    except EOFError: return ""


def _print_error(message: str) -> None:
    """Print one red user-facing error line with a plain-console fallback."""
    try:
        from rich.console import Console
        from rich.text import Text
        Console().print(Text(message, style="red"))
    except ImportError:
        print(message)


def _number(prompt: str, allowed: set[int]) -> int:
    """Prompt until an allowed menu number is entered or EOF cancels."""
    while True:
        value = _input(prompt)
        if not value: return -1
        try: number = int(value)
        except ValueError:
            print("Enter a number from the listed choices."); continue
        if number in allowed: return number
        print("That choice is not available.")


def _candidate(*, live: bool = False, scrape_only: bool = False) -> str:
    """Choose one configured candidate from a numbered list."""
    from client_config import list_candidates
    candidates = list_candidates()
    if not candidates: print("No candidates are configured."); return ""
    while True:
        for index, key in enumerate(candidates, 1): print(f"{index}. {key}")
        selected = _number("Candidate (0 to cancel): ", set(range(1, len(candidates) + 1)) | {0})
        if selected <= 0: return ""
        key = candidates[selected - 1]
        from client_config import validate_candidate
        problems = validate_candidate(key, live=live, scrape_only=scrape_only)
        if not problems: return key
        print(f"{key} cannot be used:")
        for problem in problems: print(f"  - {problem}")


def _roles(key: str) -> list[str]:
    """Choose configured roles or enter a custom LinkedIn search role."""
    from client_config import get_candidate
    candidate = get_candidate(key)
    for index, role in enumerate(candidate.search_roles, 1): print(f"{index}. {role}")
    while True:
        raw = _input("Role number, A for all roles, C for custom role(s), or Enter for primary: ").lower()
        if not raw:
            return [candidate.primary_role]
        if raw == "a":
            return list(candidate.search_roles)
        if raw == "c":
            custom = _input("Custom LinkedIn role(s), separated by semicolons: ").strip()
            custom_roles = [value.strip() for value in custom.split(";") if value.strip()]
            if custom_roles:
                return custom_roles
            print("Enter at least one role or keyword to search.")
            continue
        try:
            selected = int(raw)
            if selected < 1 or selected > len(candidate.search_roles): raise ValueError
            return [candidate.search_roles[selected - 1]]
        except ValueError:
            print("Enter a listed role number, A for all, C for custom, or press Enter for primary.")


def _mode_and_limit(candidate_key: str | None = None) -> tuple[str, int]:
    """Prompt for a bounded daily limit and Test or Live mode."""
    settings = get_settings()
    from csv_store import count_sent_today
    sent = count_sent_today()
    available = max(0, settings.max_daily_limit - sent)
    print(f"Already sent today: {sent}; remaining: {available}.")
    if available == 0:
        print("Daily sending limit is already reached.")
        return "", 0
    while True:
        raw = _input(f"Daily send limit (1-{settings.max_daily_limit}, default {settings.default_daily_limit}): ")
        try: limit = int(raw) if raw else settings.default_daily_limit
        except ValueError: print("Enter a whole number."); continue
        if 1 <= limit <= settings.max_daily_limit: break
        print(f"Limit must be between 1 and {settings.max_daily_limit}.")
    while True:
        answer = _input("Mode: T Test (default), L Live: ").lower()
        if answer in {"", "t"}: mode = "test"; break
        if answer == "l": mode = "live"; break
        print("Enter T or L.")
    if mode == "live":
        from client_config import validate_candidate
        from config import require
        if candidate_key:
            problems = validate_candidate(candidate_key, live=True)
            if problems:
                print("Live mode is blocked:")
                for problem in problems: print(f"  - {problem}")
                return "", 0
        require("GMAIL_EMAIL", "GMAIL_APP_PASSWORD", "SENDER_DISPLAY_NAME")
    remaining = min(limit, available)
    return mode, remaining


def _approval(mode: str, *, candidate_key: str | None = None, candidate_keys: list[str] | None = None,
              email_count: int = 0, limit: int = 0) -> bool:
    """Require explicit confirmation for both Test and Live actions."""
    if mode == "live":
        settings = get_settings()
        if candidate_key:
            from client_config import get_candidate
            candidate = get_candidate(candidate_key)
            cc = ", ".join((candidate.email, *candidate.cc_emails))
            print(f"Live outreach approval\nCandidate: {candidate.name}\nSender: {settings.gmail_email}\nEmails to attempt: {email_count}\nCC: {cc}\nBCC: {settings.admin_bcc_email or settings.gmail_email}")
        else:
            print(f"Live batch approval\nCandidates: {', '.join(candidate_keys or [])}\nSender: {settings.gmail_email}\nGlobal limit: {limit}\nEmails to attempt: {email_count}\nBCC: {settings.admin_bcc_email or settings.gmail_email}")
    prompt = ("Type SEND to dispatch real emails (anything else cancels): " if mode == "live"
              else "Test mode: no email will be sent. Continue? [y/N] ")
    try: answer = input(prompt).strip()
    except EOFError: answer = ""
    if (mode == "live" and answer != "SEND") or (mode == "test" and answer.lower() != "y"):
        print("Cancelled; nothing was sent.")
        return False
    return True


def _scrape(key: str, roles: list[str] | None = None):
    """Run one read-only scrape session for a candidate."""
    from linkedin_scraper import open_scrape_session, scrape_candidate
    from rich.console import Console
    from rich.table import Table
    console = Console()
    with open_scrape_session() as page:
        result = scrape_candidate(page, key, roles)
    table = Table(title="Scrape summary")
    table.add_column("Metric", style="cyan")
    table.add_column("Count", justify="right")
    for name in ("posts_seen", "saved_pending", "saved_mismatched", "rejected_bench", "rejected_non_us", "rejected_other", "no_email", "duplicates", "already_contacted"):
        table.add_row(name.replace("_", " "), str(getattr(result, name)))
    console.print(table)
    if result.extracted_records:
        details = Table(title="Extracted recruiter fields")
        for heading in ("Name", "Company", "Job title", "Email", "Profile URL", "Skills", "US based", "Real URL", "Role", "Post URL", "Status"):
            details.add_column(heading, overflow="fold")
        saved_by_url = {row.get("post_url", ""): row for row in result.saved_records}
        for record in result.extracted_records:
            saved = saved_by_url.get(record.get("post_url", ""), {})
            status = saved.get("email_sent_status", record.get("email_sent_status", "unqualified"))
            details.add_row(record.get("recruiter_name", ""), record.get("company", "") or "—",
                record.get("job_title", "") or "—", record.get("recruiter_email", "") or "—",
                record.get("recruiter_profile_url", "") or "—", record.get("skills", "") or "—", record.get("us_based", "unknown"),
                record.get("real_url", "false"), record.get("role", ""),
                record.get("post_url", "") or "—", status)
        console.print(details)
    elif result.posts_seen == 0:
        console.print("No post cards were found on LinkedIn's search page. No recruiter fields were saved. "
                      "The search may have no recent results, or LinkedIn may have changed its page layout.", style="yellow")
    else:
        console.print("No new recruiter records were saved. Check the summary counts above.", style="yellow")
    return result


def _review_for_send(key: str, rows: list[dict]) -> list[dict] | None:
    """Review pending messages and apply one-run skip or detail commands."""
    from csv_store import already_contacted, is_suppressed
    while True:
        try:
            from rich.console import Console
            from rich.table import Table
            table = Table(title=f"Pending outreach for {key}")
            for heading in ("#", "Name", "Email", "Role", "Scraped", "Post", "Description", "Flag"):
                table.add_column(heading)
            for index, row in enumerate(rows, 1):
                email = row.get("recruiter_email", "")
                flag = "SUPPRESSED" if is_suppressed(email) else "CONTACTED" if already_contacted(key, email) else ""
                desc = " ".join(str(row.get("job_description", "")).split())
                table.add_row(str(index), row.get("recruiter_name", ""), email, row.get("role", ""),
                    row.get("timestamp", ""), str(row.get("post_url", ""))[:48], desc[:80], flag)
            Console().print(table)
        except ImportError:
            for index, row in enumerate(rows, 1): print(f"{index}. {row.get('recruiter_name')} {row.get('recruiter_email')} {row.get('role')}")
        command = _input("Review: Enter continue, s 1,3-5 skip, v 4 view, q cancel: ")
        if not command: return rows
        if command.lower() == "q": return None
        view = re.fullmatch(r"(?i)v\s+(\d+)", command)
        if view:
            index = int(view.group(1))
            if 1 <= index <= len(rows): print(rows[index - 1].get("job_description", ""))
            else: print("That record number is not available.")
            continue
        skip = re.fullmatch(r"(?i)s\s+(.+)", command)
        if skip:
            indices: set[int] = set()
            try:
                for part in skip.group(1).split(","):
                    if "-" in part:
                        start, end = (int(value.strip()) for value in part.split("-", 1))
                        if start > end: raise ValueError
                        indices.update(range(start, end + 1))
                    else: indices.add(int(part.strip()))
                if any(index < 1 or index > len(rows) for index in indices): raise ValueError
                return [row for index, row in enumerate(rows, 1) if index not in indices]
            except ValueError:
                print("Invalid record list.")
                continue
        print("Unknown review command.")


def _send_pending(key: str) -> None:
    """Review and send pending records after the operator selects a mode."""
    from csv_store import load_recruiters
    from gmail_sender import send_batch
    frame = load_recruiters()
    rows = frame[(frame["candidate_key"] == key) & (frame["email_sent_status"] == "pending")].to_dict("records")
    if not rows: print("Nothing to send"); return
    rows = _review_for_send(key, rows)
    if rows is None: print("Cancelled."); return
    from csv_store import already_contacted, is_suppressed
    rows = [row for row in rows if not is_suppressed(row["recruiter_email"]) and not already_contacted(key, row["recruiter_email"])]
    if not rows: print("No records selected."); return
    print(f"{len(rows)} pending records for {key}.")
    mode, remaining = _mode_and_limit(key)
    if not mode or not _approval(mode, candidate_key=key, email_count=len(rows), limit=remaining): return
    result = send_batch(key, rows, mode=mode, limit_remaining=remaining)
    print(f"Sent: {result.sent}; test files: {result.test_written}; failed: {result.failed}; deferred: {result.deferred}; skipped: {result.skipped}")
    if result.stopped_reason: print(result.stopped_reason)


def _review() -> None:
    """List candidate pending records and optionally reset failed records."""
    from csv_store import load_recruiters, set_recruiter_status, is_suppressed, already_contacted
    key = _candidate()
    if not key: return
    frame = load_recruiters()
    subset = frame[(frame["candidate_key"] == key) & (frame["email_sent_status"].isin(["pending", "failed"]))]
    records = subset.to_dict("records")
    for offset in range(0, len(records), 20):
        print(f"Records {offset + 1}-{min(offset + 20, len(records))} of {len(records)}")
        for index, row in enumerate(records[offset:offset + 20], offset + 1):
            flag = "SUPPRESSED" if is_suppressed(row["recruiter_email"]) else "CONTACTED" if already_contacted(key, row["recruiter_email"]) else ""
            print(f"{index:4} {row['email_sent_status']:8} {row['recruiter_email']}  {row['role']}  {flag}")
        if offset + 20 < len(records) and _input("Press Enter for next page, or q to stop: ").lower() == "q": break
    if _input("Reset failed records to pending? Type RESET: ") == "RESET":
        for row in subset[subset["email_sent_status"] == "failed"].to_dict("records"):
            set_recruiter_status(key, row["recruiter_email"], row["post_url"], "pending")


def _sync_replies() -> None:
    """Run reply synchronization and display its counts."""
    from imap_reply_detector import sync_replies
    print(sync_replies())


def _followups() -> None:
    """Synchronize replies before offering eligible threaded follow-ups."""
    from imap_reply_detector import sync_replies
    from followup_sender import find_eligible, send_followups
    synced = sync_replies()
    print(f"Reply sync complete: {synced.newly_replied} new replies.")
    rows = find_eligible()
    if not rows: print("Nothing eligible for follow-up"); return
    for row in rows: print(f"{row['recruiter_email']}  {row['role']}  {row['timestamp']}")
    mode, remaining = _mode_and_limit()
    if mode == "live":
        from config import require
        require("GMAIL_EMAIL", "GMAIL_APP_PASSWORD", "SENDER_DISPLAY_NAME")
    if not mode or not _approval(mode, email_count=min(len(rows), remaining), limit=remaining): return
    result = send_followups(mode=mode, limit_remaining=remaining)
    print(f"Follow-ups sent: {result.sent}; test files: {result.test_written}; failed: {result.failed}")


def _suppression() -> None:
    """List, add, or remove addresses from the global suppression list."""
    from csv_store import add_suppression, load_suppression, load_recruiters
    from csv_store import _ensure
    from config import PATHS
    _ensure(PATHS.suppression)
    entries = load_suppression()
    print("Suppressed addresses:")
    for address in sorted(entries): print("  " + address)
    action = _number("1 Add, 2 Remove, 0 Back: ", {0, 1, 2})
    if action == 1:
        email = _input("Email: ")
        if email: add_suppression(email, "manual", "menu"); print("Suppression saved.")
    elif action == 2:
        email = _input("Exact email to remove: ")
        if email and email in entries and _input('Type REMOVE to confirm: ') == "REMOVE":
            import csv_store
            from lock_util import file_lock
            with file_lock("csv"):
                header, rows = csv_store._read_rows(PATHS.suppression)
                rows = [row for row in rows if row.get("email", "").lower() != email]
                csv_store._atomic_write(PATHS.suppression, header, rows)
            print("Address removed.")


def _self_check() -> None:
    """Show readiness for linked services without displaying any credential values."""
    try: settings = get_settings()
    except ConfigError as exc:
        print(f"Configuration needs attention: {exc}")
        return
    candidate_count = len(__import__("client_config").list_candidates())
    linkedin = "SAVED (not checked)" if PATHS.session.is_file() else "MISSING"
    pdf_ready = shutil.which(settings.libreoffice_path) is not None if settings.pdf_engine == "libreoffice" else os.name == "nt" and importlib.util.find_spec("docx2pdf") is not None
    states = [("LinkedIn session", linkedin), ("Gmail", bool(settings.gmail_email and settings.gmail_app_password)),
        ("Gemini", bool(settings.gemini_api_key and settings.gemini_model)),
        ("OpenRouter", bool(settings.openrouter_api_key and settings.openrouter_model)),
        ("Groq", bool(settings.groq_api_key and settings.groq_model)), ("PDF engine", pdf_ready)]
    for name, ready in states:
        status = ready if isinstance(ready, str) else "READY" if ready else "NOT CONFIGURED"
        print(f"{status:20} {name}")
    print(f"Candidates configured: {candidate_count}")


def _run_pipeline() -> None:
    """Run discovery and then offer outreach for one candidate."""
    key = _candidate()
    if not key: return
    _scrape(key, _roles(key))
    _send_pending(key)


def _batch() -> None:
    """Run a bounded candidate batch under one global daily send limit."""
    from client_config import list_candidates
    from csv_store import load_recruiters
    from gmail_sender import send_batch
    mode, limit = _mode_and_limit()
    if not mode: return
    keys = list_candidates()
    from client_config import validate_candidate
    eligible = []
    print("Batch candidates:")
    for key in keys:
        problems = validate_candidate(key, live=(mode == "live"))
        if problems: print(f"  SKIP {key}: " + "; ".join(problems))
        else:
            print(f"  RUN  {key}")
            eligible.append(key)
    keys = eligible
    if not keys: print("No candidates passed validation."); return
    if mode == "live":
        from config import require
        require("GMAIL_EMAIL", "GMAIL_APP_PASSWORD", "SENDER_DISPLAY_NAME")
    if not _approval(mode, candidate_keys=keys, email_count=limit, limit=limit): return
    summaries: dict[str, dict[str, int]] = {}
    from errors import ScrapeBlocked, SessionExpired
    from csv_store import is_suppressed, already_contacted
    from linkedin_scraper import open_scrape_session, scrape_candidate
    try:
        with open_scrape_session() as page:
            for key in keys:
                summaries[key] = {"scraped": 0, "saved": 0, "sent": 0, "failed": 0, "deferred": 0}
                try:
                    result_scrape = scrape_candidate(page, key)
                    summaries[key]["scraped"] = result_scrape.posts_seen
                    summaries[key]["saved"] = result_scrape.saved_pending
                except (SessionExpired, ScrapeBlocked, SendAbort):
                    raise
                except AppError as exc:
                    logger.error("Batch candidate failed candidate=%s error=%s", key, exc)
                    print(f"{key}: {exc}"); continue
                frame = load_recruiters()
                rows = frame[(frame["candidate_key"] == key) & (frame["email_sent_status"] == "pending")].to_dict("records")
                rows = [row for row in rows if not is_suppressed(row["recruiter_email"]) and not already_contacted(key, row["recruiter_email"])]
                try:
                    result = send_batch(key, rows, mode=mode, limit_remaining=limit)
                except (SessionExpired, ScrapeBlocked, SendAbort):
                    raise
                except AppError as exc:
                    logger.error("Batch candidate send failed candidate=%s error=%s", key, exc)
                    print(f"{key}: {exc}"); continue
                summaries[key].update(sent=result.sent + result.test_written, failed=result.failed, deferred=result.deferred)
                limit -= result.sent + result.test_written
                if limit <= 0: print("Daily limit reached."); break
    except AppError:
        raise
    print("Batch summary:")
    for key, counts in summaries.items(): print(f"{key}: " + ", ".join(f"{name}={value}" for name, value in counts.items()))
    print("Next: sync replies (6), send follow-ups (7), and generate analytics (9).")


def _advanced_menu() -> None:
    """Show less-used outreach and reporting tools only when requested."""
    while True:
        print(MORE_TOOLS_MENU)
        choice = _number("Choose a tool (0 to return): ", set(range(9)))
        if choice <= 0:
            return
        if choice == 1: _run_pipeline()
        elif choice == 2: _review()
        elif choice == 3:
            key = _candidate()
            if key: _send_pending(key)
        elif choice == 4: _sync_replies()
        elif choice == 5: _followups()
        elif choice == 6: _batch()
        elif choice == 7:
            from analytics import generate_report
            path = generate_report()
            print(f"Report written to {path}")
            if _input("Open report? (y/N): ").lower() == "y": webbrowser.open(path.as_uri())
        elif choice == 8: _suppression()


def dispatch(choice: int) -> bool:
    """Execute a focused main-menu action; return False only when exiting."""
    if choice == 0: return False
    if choice == 1:
        key = _candidate(scrape_only=True)
        if key: _scrape(key, _roles(key))
    elif choice == 2:
        from linkedin_login import run_login_flow
        run_login_flow()
    elif choice == 3: _advanced_menu()
    return True


def main() -> int:
    """Initialize logging and run the resilient interactive menu loop."""
    setup_logging()
    from pdf_export import cleanup_scratch
    for directory in (PATHS.clients, PATHS.scratch, PATHS.outbox_test, PATHS.logs, PATHS.backups):
        directory.mkdir(parents=True, exist_ok=True)
    cleanup_scratch()
    try:
        from csv_store import load_recruiters, load_history, load_suppression
        load_recruiters(); load_history(); load_suppression()
    except AppError as exc:
        logger.error("Startup data migration failed: %s", exc)
        print(f"Data error: {exc} (see {PATHS.logs / 'app.log'})")
    _self_check()
    while True:
        print(MENU)
        try:
            choice = _number("Choose an option: ", {0, 1, 2, 3})
        except KeyboardInterrupt:
            print("\nMenu input cancelled.")
            continue
        if choice < 0: return 0
        try:
            if not dispatch(choice): return 0
        except KeyboardInterrupt:
            print("\nCurrent step cancelled; returning to the menu.")
            logger.info("Operator interrupted current workflow")
        except AppError as exc:
            logger.error("Operation aborted: %s", exc)
            _print_error(f"Error: {exc} (see {PATHS.logs / 'app.log'})")
        except Exception:
            logger.exception("Unexpected application error")
            _print_error("Unexpected error, see logs/app.log")


if __name__ == "__main__":
    raise SystemExit(main())
