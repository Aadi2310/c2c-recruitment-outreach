"""Read-only Gmail IMAP scanning and threaded recruiter reply matching."""
from __future__ import annotations
import email
import imaplib
import logging
import re
import ssl
from dataclasses import dataclass
from datetime import date, timedelta
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime
from config import get_settings, require
from csv_store import add_suppression, load_history, mark_replied
from errors import AppError
from utils import imap_date, now, parse_ts

logger = logging.getLogger(__name__)


@dataclass
class InboundMessage:
    """Decoded inbound message headers and mailbox UID."""
    uid: bytes
    sender: str
    subject: str
    date: object
    in_reply_to: str
    references: str
    message_id: str
    auto_submitted: str


@dataclass
class SyncSummary:
    """Counts from one reply synchronization run."""
    scanned: int = 0
    matched: int = 0
    newly_replied: int = 0
    opt_outs: int = 0
    bounces: int = 0
    ignored_auto_replies: int = 0


def parse_headers(raw: bytes) -> InboundMessage:
    """Parse and decode one IMAP header fetch payload."""
    block = raw
    if b"\r\n\r\n" in block: block = block.split(b"\r\n\r\n", 1)[0]
    message = email.message_from_bytes(block)
    subject = str(make_header(decode_header(message.get("Subject", ""))))
    sender = parseaddr(message.get("From", ""))[1].lower()
    try: sent_date = parsedate_to_datetime(message.get("Date", ""))
    except (TypeError, ValueError): sent_date = None
    return InboundMessage(b"", sender, subject, sent_date, message.get("In-Reply-To", ""),
                          message.get("References", ""), message.get("Message-ID", ""), message.get("Auto-Submitted", ""))


def is_auto_reply(subject: str, headers) -> bool:
    """Recognize automatic responses from standard header and subject signals."""
    auto = headers.get("Auto-Submitted", "no") if hasattr(headers, "get") else "no"
    return auto.lower() != "no" or bool(re.match(r"(?i)^(automatic reply|auto[- ]?reply|out of office|autoreply)", subject.strip()))


def detect_opt_out(body_text: str) -> bool:
    """Detect explicit stop language in the unquoted top reply text."""
    lines = []
    for line in body_text.splitlines():
        if re.match(r"(?i)^\s*(?:on .* wrote:|from:)", line): break
        if line.lstrip().startswith(">"):
            continue
        lines.append(line)
    return bool(re.search(r"(?i)\b(stop|unsubscribe|remove me|do not contact|don'?t contact|take me off)\b", "\n".join(lines)))


def _body_text(raw: bytes) -> str:
    """Decode the first text/plain part, with a stripped HTML fallback."""
    message = email.message_from_bytes(raw)
    parts = message.walk() if message.is_multipart() else [message]
    html_fallback = ""
    for part in parts:
        if part.get_content_disposition() == "attachment": continue
        payload = part.get_payload(decode=True) or b""
        charset = part.get_content_charset() or "utf-8"
        text = payload.decode(charset, errors="replace")
        if part.get_content_type() == "text/plain": return text[:4000]
        if part.get_content_type() == "text/html": html_fallback = re.sub(r"<[^>]+>", " ", text)
    return (html_fallback or raw.decode("utf-8", errors="replace"))[:4000]


def sync_replies() -> SyncSummary:
    """Scan recent inbox headers in read-only batches and mark matched threads replied."""
    pending_frame = load_history()
    pending = pending_frame[(pending_frame["email_sent_status"] == "sent") & (pending_frame["replied"] == "0")].to_dict("records")
    summary = SyncSummary()
    if not pending: return summary
    settings = get_settings()
    require("GMAIL_EMAIL", "GMAIL_APP_PASSWORD")
    oldest_values = [parse_ts(row.get("timestamp", "")) for row in pending]
    parsed = [item.date() for item in oldest_values if item]
    start = max(min(parsed) - timedelta(days=1), now().date() - timedelta(days=settings.reply_scan_max_days)) if parsed else now().date() - timedelta(days=30)
    client = None
    completed_batches = 0
    try:
        client = imaplib.IMAP4_SSL("imap.gmail.com", 993, ssl_context=ssl.create_default_context(), timeout=60)
        client.login(settings.gmail_email, settings.gmail_app_password)
        status, _ = client.select("INBOX", readonly=True)
        if status != "OK": raise AppError("Could not select Gmail INBOX in read-only mode")
        status, data = client.search(None, "SINCE", imap_date(start))
        if status != "OK": raise AppError("Gmail IMAP search failed")
        ids = data[0].split() if data else []
        for offset in range(0, len(ids), 100):
            reconnected = False
            for uid in ids[offset:offset + 100]:
                try:
                    status, fetched = client.fetch(uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE IN-REPLY-TO REFERENCES MESSAGE-ID AUTO-SUBMITTED)])")
                except (imaplib.IMAP4.abort, OSError, TimeoutError) as exc:
                    if reconnected: raise AppError(f"Gmail IMAP disconnected after {completed_batches} batches") from exc
                    reconnected = True
                    try:
                        try: client.logout()
                        except Exception: pass
                        client = imaplib.IMAP4_SSL("imap.gmail.com", 993, ssl_context=ssl.create_default_context(), timeout=60)
                        client.login(settings.gmail_email, settings.gmail_app_password)
                        client.select("INBOX", readonly=True)
                        status, fetched = client.fetch(uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE IN-REPLY-TO REFERENCES MESSAGE-ID AUTO-SUBMITTED)])")
                    except Exception as reconnect_error:
                        raise AppError(f"Gmail IMAP reconnect failed after {completed_batches} batches") from reconnect_error
                if status != "OK": continue
                raw = next((item[1] for item in fetched if isinstance(item, tuple)), b"")
                inbound = parse_headers(raw)
                inbound.uid = uid
                summary.scanned += 1
                if inbound.sender == settings.gmail_email.lower(): continue
                if inbound.sender.split("@", 1)[0] in {"mailer-daemon", "postmaster"}:
                    summary.bounces += 1; continue
                if is_auto_reply(inbound.subject, email.message_from_bytes(raw)):
                    summary.ignored_auto_replies += 1; continue
                thread_ids = set(re.findall(r"<[^>]+>", inbound.in_reply_to + " " + inbound.references))
                row = next((r for r in pending if r.get("message_id") and r["message_id"] in thread_ids), None)
                if row is None:
                    matches = [r for r in pending if r.get("recruiter_email", "").lower() == inbound.sender]
                    if inbound.date:
                        try: inbound_date = inbound.date.replace(tzinfo=None)
                        except Exception: inbound_date = inbound.date
                        matches = [r for r in matches if not parse_ts(r.get("timestamp", "")) or parse_ts(r["timestamp"]) <= inbound_date + timedelta(minutes=2)]
                    row = max(matches, key=lambda r: r.get("timestamp", "")) if matches else None
                if not row: continue
                summary.matched += 1
                if mark_replied(row["message_id"]):
                    summary.newly_replied += 1
                    logger.info("Reply matched candidate=%s recruiter=%s message_id=%s", row.get("candidate", ""), row.get("recruiter_email", ""), row.get("message_id", ""))
                try:
                    status, full = client.fetch(uid, "(BODY.PEEK[TEXT]<0.4000>)")
                except (imaplib.IMAP4.abort, OSError, TimeoutError) as exc:
                    if reconnected: raise AppError(f"Gmail IMAP disconnected after {completed_batches} batches") from exc
                    reconnected = True
                    try:
                        try: client.logout()
                        except Exception: pass
                        client = imaplib.IMAP4_SSL("imap.gmail.com", 993, ssl_context=ssl.create_default_context(), timeout=60)
                        client.login(settings.gmail_email, settings.gmail_app_password)
                        client.select("INBOX", readonly=True)
                        status, full = client.fetch(uid, "(BODY.PEEK[TEXT]<0.4000>)")
                    except Exception as reconnect_error:
                        raise AppError(f"Gmail IMAP reconnect failed after {completed_batches} batches") from reconnect_error
                body = next((item[1] for item in full if isinstance(item, tuple)), b"") if status == "OK" else b""
                if detect_opt_out(_body_text(body)):
                    add_suppression(inbound.sender, "opt_out_reply", inbound.subject)
                    summary.opt_outs += 1
                    logger.info("Recruiter opt-out recorded sender=%s message_id=%s", inbound.sender, inbound.message_id)
                pending.remove(row)
            completed_batches += 1
        return summary
    except imaplib.IMAP4.error as exc:
        lower = str(exc).lower()
        message = ("Enable IMAP in Gmail settings" if "disabled" in lower else
                   "Gmail rejected the login. Use an App Password (2-Step Verification must be on)." if "auth" in lower or "password" in lower else
                   "Gmail IMAP operation failed")
        raise AppError(message) from exc
    except (OSError, TimeoutError) as exc:
        raise AppError(f"Gmail IMAP failed after {completed_batches} batches") from exc
    finally:
        if client:
            try: client.close()
            except Exception: pass
            try: client.logout()
            except Exception: pass
