"""Approval-gated Gmail outreach with durable records and a network-free test mode."""
from __future__ import annotations
import logging
import os
import smtplib
import socket
import ssl
import time
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path
from typing import Callable

import csv_store
from ai_client import AIError
from client_config import Candidate, get_candidate
from config import PATHS, get_settings, require
from errors import ResumeError, SendAbort
from jd_keywords import find_keywords
from linkedin_scraper import matches_strict_filter
from resume_customizer import CustomizeResult
from text_utils import is_valid_email
from utils import sanitize_header, slug, ts

logger = logging.getLogger(__name__)
CUSTOMIZER_REGISTRY: dict[str, Callable[..., CustomizeResult]] = {}


@dataclass
class SendOutcome:
    """One recruiter delivery result."""
    status: str
    message_id: str = ""
    subject: str = ""
    error: str = ""


@dataclass
class BatchSummary:
    """Aggregate delivery results for a send run."""
    attempted: int = 0
    sent: int = 0
    failed: int = 0
    skipped: int = 0
    deferred: int = 0
    test_written: int = 0
    stopped_reason: str = ""


def _close_smtp(smtp) -> None:
    """Close a live SMTP connection without hiding the original failure."""
    if smtp is None: return
    try: smtp.quit()
    except Exception:
        try: smtp.close()
        except Exception: pass


def customize_resume(candidate_key: str, role: str, job_description: str) -> CustomizeResult:
    """Dispatch to a registered client customizer or the default implementation."""
    if candidate_key in CUSTOMIZER_REGISTRY:
        return CUSTOMIZER_REGISTRY[candidate_key](candidate_key, role, job_description)
    from resume_customizer import customize_resume as default_customizer
    return default_customizer(candidate_key, role, job_description)


def is_sendable(record: dict, candidate: Candidate, *, read_only: bool = False) -> tuple[bool, str]:
    """Check the live status, address, suppression, identity, and job filters."""
    if record.get("email_sent_status") != "pending": return False, "not_pending"
    email = str(record.get("recruiter_email", "")).strip().lower()
    if not is_valid_email(email): return False, "invalid_email"
    if csv_store.is_suppressed(email, create=not read_only): return False, "suppressed"
    if csv_store.already_contacted(candidate.key, email, create=not read_only): return False, "already_contacted"
    settings = get_settings()
    own = {settings.gmail_email.lower(), settings.admin_bcc_email.lower(), candidate.email.lower(), *(x.lower() for x in candidate.cc_emails)}
    if email in own: return False, "self_address"
    verdict = matches_strict_filter(str(record.get("job_description", "")), candidate.key, str(record.get("role", "")))
    if not verdict.ok: return False, "mismatched_role" if verdict.reason == "mismatched_role" else verdict.reason
    if len(str(record.get("job_description", "")).strip()) < 40: return False, "jd_too_short"
    return True, "ok"


def build_subject(candidate: Candidate, role: str) -> str:
    """Construct a safe subject capped at 120 characters, preserving the candidate name."""
    suffix = f" | {candidate.name} | {candidate.experience} | {candidate.location} | C2C"
    available = max(1, 120 - len(suffix))
    return sanitize_header(role[:available].rstrip() + suffix)[:120]


def _join_keywords(keywords: list[str]) -> str:
    """Join up to three verified skills with natural punctuation."""
    if len(keywords) == 1: return keywords[0]
    if len(keywords) == 2: return f"{keywords[0]} and {keywords[1]}"
    if len(keywords) >= 3: return f"{keywords[0]}, {keywords[1]} and {keywords[2]}"
    return ""


def build_body(candidate: Candidate, recruiter_name: str, role: str, keywords: list[str]) -> str:
    """Render the approved plain-text representative outreach template."""
    first = recruiter_name.strip().split()[0] if recruiter_name.strip() and recruiter_name.strip().lower() != "hiring manager" else ""
    greeting = f"Hi {first}," if 2 <= len(first) <= 30 and first.replace("'", "").replace("-", "").isalpha() else "Hello,"
    if len(keywords) >= 3:
        hook = f"The requirements you mention ({_join_keywords(keywords)}) match {candidate.name}'s hands-on project experience."
    elif len(keywords) == 2:
        hook = f"The requirements you mention ({_join_keywords(keywords)}) match {candidate.name}'s hands-on project experience."
    elif len(keywords) == 1:
        hook = f"The focus on {keywords[0]} matches {candidate.name}'s hands-on project experience."
    else:
        hook = f"This role looks like a strong fit for {candidate.name}'s background as a {candidate.primary_role}."
    s = get_settings()
    return (f"{greeting}\n\nI came across your LinkedIn post about the {role} opening and I am reaching out on behalf of {candidate.name}, who is available for Corp-to-Corp (C2C) contract roles in the United States.\n\n{hook}\n\nCandidate snapshot\nName: {candidate.name}\nTarget role: {role}\nExperience: {candidate.experience}\nLocation: {candidate.location} (relocation: {candidate.relocation})\nWork authorization: {candidate.work_auth}\nAvailability: {candidate.availability}\nPhone: {candidate.phone}\nEmail: {candidate.email}\nLinkedIn: {candidate.linkedin}\n\n{candidate.name}'s resume, tailored to this role, is attached. If the position is still open, please share the next steps, the full job description and the rate range.\n\nThank you,\n{s.sender_display_name}\nOn behalf of {candidate.name}\n\nIf you would prefer not to receive messages like this, reply with the word STOP and we will not contact you again.")


def _cc(candidate: Candidate, recruiter: str) -> list[str]:
    """Deduplicate candidate copy addresses, excluding the recruiter."""
    return list(dict.fromkeys(email.strip().lower() for email in (candidate.email, *candidate.cc_emails)
                              if email.strip() and email.strip().lower() != recruiter.lower()))


def build_message(candidate: Candidate, record: dict, pdf_path: Path, subject: str, body: str) -> EmailMessage:
    """Build a MIME message with transparent CC and a PDF, excluding BCC from headers."""
    settings = get_settings()
    to = record["recruiter_email"].strip().lower()
    cc = _cc(candidate, to)
    message = EmailMessage()
    message["From"] = formataddr((sanitize_header(settings.sender_display_name), settings.gmail_email))
    message["To"] = sanitize_header(to)
    if cc: message["Cc"] = ", ".join(cc)
    message["Date"] = formatdate(localtime=True)
    domain = settings.gmail_email.rsplit("@", 1)[-1]
    message["Message-ID"] = make_msgid(domain=domain)
    message["Subject"] = sanitize_header(subject)
    message.set_content(body)
    path = Path(pdf_path)
    if path.stat().st_size > 10 * 1024 * 1024: raise ResumeError("resume PDF exceeds 10 MB")
    attachment_name = f"{slug(candidate.name).replace('-', '_')}_Resume_{ts().replace('-', '').replace(':', '').replace(' ', '')}.pdf"
    message.add_attachment(path.read_bytes(), maintype="application", subtype="pdf", filename=attachment_name)
    return message


def open_smtp() -> smtplib.SMTP:
    """Authenticate to Gmail SMTP, falling back to implicit TLS if STARTTLS fails."""
    require("GMAIL_EMAIL", "GMAIL_APP_PASSWORD")
    settings = get_settings()
    context = ssl.create_default_context()
    smtp = None
    try:
        smtp = smtplib.SMTP("smtp.gmail.com", 587, timeout=30)
        smtp.ehlo(); smtp.starttls(context=context); smtp.ehlo()
        smtp.login(settings.gmail_email, settings.gmail_app_password)
        return smtp
    except smtplib.SMTPAuthenticationError as exc:
        _close_smtp(smtp)
        raise SendAbort("Gmail rejected the login. Use an App Password (2-Step Verification must be on).") from exc
    except (socket.timeout, OSError, smtplib.SMTPException, ssl.SSLError):
        _close_smtp(smtp)
        try:
            smtp = smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30, context=context)
            smtp.login(settings.gmail_email, settings.gmail_app_password)
            logger.info("Using Gmail SMTP SSL transport")
            return smtp
        except smtplib.SMTPAuthenticationError as exc:
            _close_smtp(smtp)
            raise SendAbort("Gmail rejected the login. Use an App Password (2-Step Verification must be on).") from exc
        except Exception as exc:
            _close_smtp(smtp)
            raise SendAbort("Could not connect or authenticate to Gmail SMTP.") from exc


def _history(record: dict, candidate_key: str, status: str, subject: str, message_id: str = "", error: str = "") -> None:
    """Persist one outcome before changing the recruiter row state."""
    if error:
        logger.warning("Outreach outcome candidate=%s recruiter=%s status=%s reason=%s",
                       candidate_key, record.get("recruiter_email", ""), status, error[:200])
    csv_store.append_history({"recruiter_name": record.get("recruiter_name", ""), "recruiter_email": record.get("recruiter_email", ""),
        "role": record.get("role", ""), "post_url": record.get("post_url", ""), "candidate": candidate_key,
        "email_sent_status": status, "timestamp": ts(), "subject": subject, "message_id": message_id,
        "followup_count": "0", "last_followup_at": "", "replied": "0"})
    csv_store.set_recruiter_status(candidate_key, record.get("recruiter_email", ""), record.get("post_url", ""), status)


def send_batch(candidate_key: str, records: list[dict], *, mode: str, limit_remaining: int) -> BatchSummary:
    """Customize and send pending records; Test mode writes EML only and never opens SMTP."""
    if mode not in {"test", "live"}: raise ValueError("mode must be test or live")
    candidate = get_candidate(candidate_key)
    if mode == "live":
        issues = __import__("client_config").validate_candidate(candidate_key, live=True)
        if issues: raise SendAbort("Live mode is blocked: " + "; ".join(issues))
    summary = BatchSummary()
    ordered = sorted(records, key=lambda row: row.get("timestamp", ""))
    if mode == "test": ordered = ordered[:3]
    smtp = None
    consecutive_ai_failures = 0
    consecutive_spam_rejections = 0
    sent_this_run: set[str] = set()
    for index, record in enumerate(ordered):
        if summary.sent + summary.test_written >= limit_remaining:
            summary.stopped_reason = "daily limit reached"; break
        record_email = str(record.get("recruiter_email", "")).strip().lower()
        if record_email in sent_this_run:
            summary.skipped += 1
            logger.info("Skipping duplicate in-run send candidate=%s recruiter=%s post=%s", candidate_key, record_email, record.get("post_url", ""))
            continue
        ok, reason = is_sendable(record, candidate, read_only=(mode == "test"))
        if not ok:
            summary.skipped += 1
            if mode == "live" and reason in {"invalid_email", "self_address", "jd_too_short"}:
                _history(record, candidate_key, "failed", build_subject(candidate, record.get("role", "")))
            elif mode == "live" and reason == "mismatched_role": csv_store.set_recruiter_status(candidate_key, record.get("recruiter_email", ""), record.get("post_url", ""), "mismatched_role")
            continue
        summary.attempted += 1
        logger.info("Preparing outreach candidate=%s recruiter=%s post=%s", candidate_key, record_email, record.get("post_url", ""))
        try:
            result = customize_resume(candidate_key, record["role"], record["job_description"])
        except AIError:
            summary.deferred += 1
            consecutive_ai_failures += 1
            if consecutive_ai_failures >= 3: summary.stopped_reason = "AI providers unavailable"; break
            continue
        except ResumeError as exc:
            subject = build_subject(candidate, record["role"])
            if mode == "live": _history(record, candidate_key, "failed", subject, error=str(exc)[:200])
            summary.failed += 1
            continue
        if not result.used_ai and not get_settings().allow_original_resume_fallback:
            summary.deferred += 1; continue
        consecutive_ai_failures = 0
        subject = build_subject(candidate, record["role"])
        resume_keywords = {keyword.lower() for keyword in find_keywords(result.resume_text)}
        keywords = [keyword for keyword in find_keywords(record["job_description"]) if keyword.lower() in resume_keywords][:3]
        try:
            message = build_message(candidate, record, result.pdf_path, subject, build_body(candidate, record.get("recruiter_name", ""), record["role"], keywords))
        except ResumeError as exc:
            if mode == "live": _history(record, candidate_key, "failed", subject, error=str(exc)[:200])
            summary.failed += 1
            continue
        if mode == "test":
            PATHS.outbox_test.mkdir(parents=True, exist_ok=True)
            filename = f"{ts().replace('-', '').replace(':', '').replace(' ', '_')}_{slug(record.get('recruiter_email', 'record'))}.eml"
            (PATHS.outbox_test / filename).write_bytes(message.as_bytes())
            summary.test_written += 1
            continue
        require("GMAIL_EMAIL", "GMAIL_APP_PASSWORD", "SENDER_DISPLAY_NAME")
        to_addrs = list(dict.fromkeys([record["recruiter_email"].lower(), *_cc(candidate, record["recruiter_email"]), get_settings().admin_bcc_email.lower()]))
        if not smtp: smtp = open_smtp()
        try:
            try: smtp.noop()
            except Exception:
                _close_smtp(smtp)
                smtp = open_smtp()
            refused = smtp.send_message(message, from_addr=get_settings().gmail_email, to_addrs=to_addrs)
            if refused and record_email in {address.lower() for address in refused}:
                raise smtplib.SMTPRecipientsRefused(refused)
            message_id = message["Message-ID"]
            sent_this_run.add(record_email)
            try:
                _history(record, candidate_key, "sent", subject, message_id)
            except Exception as exc:
                record["email_sent_status"] = "sent"
                PATHS.logs.mkdir(parents=True, exist_ok=True)
                with (PATHS.logs / "unrecorded_sends.log").open("a", encoding="utf-8-sig") as stream:
                    stream.write(f"{ts()}\t{candidate_key}\t{record_email}\t{subject}\t{message_id}\n")
                logger.error("Email sent but history write failed candidate=%s recruiter=%s message_id=%s error=%s", candidate_key, record_email, message_id, type(exc).__name__)
                print(f"WARNING: email to {record_email} was sent but could not be recorded. Check Gmail Sent and logs/unrecorded_sends.log.")
            summary.sent += 1
            consecutive_spam_rejections = 0
            logger.info("Outreach sent candidate=%s recruiter=%s message_id=%s", candidate_key, record_email, message_id)
        except smtplib.SMTPAuthenticationError as exc:
            _close_smtp(smtp)
            raise SendAbort("Gmail rejected the login. Use an App Password (2-Step Verification must be on).") from exc
        except smtplib.SMTPRecipientsRefused:
            _history(record, candidate_key, "failed", subject); summary.failed += 1
            consecutive_spam_rejections = 0
        except smtplib.SMTPDataError as exc:
            if exc.smtp_code in {421, 452} or (exc.smtp_code == 550 and "5.4.5" in str(exc)):
                _close_smtp(smtp)
                raise SendAbort("Gmail sending limit reached") from exc
            if exc.smtp_code == 554:
                consecutive_spam_rejections += 1
                if consecutive_spam_rejections >= 3:
                    _close_smtp(smtp)
                    raise SendAbort("Gmail rejected three consecutive messages as spam") from exc
            else:
                consecutive_spam_rejections = 0
            _history(record, candidate_key, "failed", subject); summary.failed += 1
        except (smtplib.SMTPServerDisconnected, socket.timeout, TimeoutError, OSError):
            logger.warning("Ambiguous delivery for candidate=%s recruiter=%s; check Gmail Sent folder", candidate_key, record_email)
            _history(record, candidate_key, "failed", subject); summary.failed += 1
        except KeyboardInterrupt:
            logger.warning("Sending interrupted candidate=%s recruiter=%s; delivery may be ambiguous", candidate_key, record_email)
            try:
                _history(record, candidate_key, "failed", subject)
            except Exception as exc:
                logger.error("Could not record interrupted send candidate=%s recruiter=%s error=%s", candidate_key, record_email, type(exc).__name__)
            _close_smtp(smtp)
            raise
        except smtplib.SMTPException as exc:
            _history(record, candidate_key, "failed", subject); summary.failed += 1
            logger.warning("SMTP failure for %s: %s", record.get("recruiter_email"), str(exc)[:200])
            consecutive_spam_rejections = 0
        if index + 1 < len(ordered): time.sleep(get_settings().send_delay_seconds)
    _close_smtp(smtp)
    return summary
