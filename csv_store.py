"""Locked, validated and atomic CSV persistence for recruitment records."""
from __future__ import annotations

import csv
import logging
import os
import shutil
import tempfile
import time
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

from config import PATHS
from lock_util import file_lock
from utils import collapse_ws, now, ts

RECRUITER_COLUMNS = ["recruiter_name", "recruiter_email", "role", "post_url", "job_description",
                     "email_sent_status", "timestamp", "candidate_key", "company", "job_title",
                     "skills", "us_based", "recruiter_profile_url", "real_url"]
HISTORY_COLUMNS = ["recruiter_name", "recruiter_email", "role", "post_url", "candidate",
                   "email_sent_status", "timestamp", "subject", "message_id", "followup_count",
                   "last_followup_at", "replied"]
SUPPRESSION_COLUMNS = ["email", "reason", "added_at", "source"]
_STATUS = {"pending", "sent", "failed", "mismatched_role"}
_HISTORY_STATUS = {"sent", "failed"}
logger = logging.getLogger(__name__)


from errors import DataStoreError


def _columns(path: Path) -> list[str]:
    return {PATHS.recruiters: RECRUITER_COLUMNS,
            PATHS.history: HISTORY_COLUMNS,
            PATHS.suppression: SUPPRESSION_COLUMNS}[path]


def _backup(path: Path) -> None:
    """Back up a file before schema migration and retain its five newest copies."""
    PATHS.backups.mkdir(parents=True, exist_ok=True)
    stamp = now().strftime("%Y%m%d_%H%M%S")
    target = PATHS.backups / f"{path.name}.{stamp}.bak"
    counter = 1
    while target.exists():
        target = PATHS.backups / f"{path.name}.{stamp}_{counter}.bak"
        counter += 1
    shutil.copy2(path, target)
    copies = sorted(PATHS.backups.glob(f"{path.name}.*.bak"), key=lambda item: item.stat().st_mtime, reverse=True)
    for old in copies[5:]:
        old.unlink()


def _read_rows(path: Path, *, create: bool = True) -> tuple[list[str], list[dict[str, str]]]:
    """Read and strictly validate a CSV without allowing pandas type inference."""
    columns = _columns(path)
    if not path.exists():
        if create:
            path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(path, columns, [])
        return columns.copy(), []
    try:
        stream = None
        for attempt in range(5):
            try:
                stream = path.open("r", encoding="utf-8-sig", newline="")
                break
            except PermissionError as exc:
                if attempt == 4:
                    raise DataStoreError(f"Close {path.name} (it is open in another program) and retry.") from exc
                time.sleep(1)
        assert stream is not None
        with stream:
            reader = csv.reader(stream)
            header = next(reader, None)
            if header is None:
                _atomic_write(path, columns, [])
                return columns.copy(), []
            if len(header) != len(set(header)) or any(not field for field in header):
                raise DataStoreError(f"{path.name}: invalid header on line 1")
            rows = []
            for line, values in enumerate(reader, start=2):
                if not values and not header:
                    continue
                if len(values) != len(header):
                    raise DataStoreError(f"{path.name}: wrong number of fields on line {line}")
                rows.append(dict(zip(header, values)))
    except DataStoreError:
        raise
    except (csv.Error, UnicodeError, OSError) as exc:
        raise DataStoreError(f"Could not read {path.name}: {exc}") from exc
    migrated = columns + [column for column in header if column not in columns]
    if migrated != header:
        _backup(path)
        defaults = {"followup_count": "0", "replied": "0"}
        rows = [{key: row.get(key, defaults.get(key, "")) for key in migrated} for row in rows]
        _atomic_write(path, migrated, rows)
    return migrated, rows


def _atomic_write(path: Path, header: list[str], rows: list[dict[str, Any]]) -> None:
    """Write a complete CSV to a same-directory temporary file and atomically replace it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8-sig", newline="", delete=False,
                                         dir=path.parent, prefix=f".{path.name}.", suffix=".tmp") as stream:
            temp_path = Path(stream.name)
            writer = csv.DictWriter(stream, fieldnames=header, extrasaction="ignore", quoting=csv.QUOTE_MINIMAL)
            writer.writeheader()
            writer.writerows(rows)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(5):
            try:
                os.replace(temp_path, path)
                temp_path = None
                return
            except PermissionError:
                if attempt == 4:
                    raise DataStoreError(f"Close {path.name} (it is open in another program) and retry.")
                time.sleep(1)
    except DataStoreError:
        raise
    except PermissionError as exc:
        raise DataStoreError(f"Close {path.name} (it is open in another program) and retry.") from exc
    except (OSError, csv.Error) as exc:
        raise DataStoreError(f"Could not write {path.name}: {exc}") from exc
    finally:
        if temp_path:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass


def _ensure(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    """Ensure a file exists and safely apply any canonical-header migration."""
    with file_lock("csv"):
        return _read_rows(path)


def _frame(path: Path, *, create: bool = True) -> pd.DataFrame:
    """Load a CSV as strings with no implicit NA or number conversion."""
    if create:
        _ensure(path)
    elif not path.exists():
        return pd.DataFrame(columns=_columns(path), dtype=str)
    return pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")


def load_recruiters() -> pd.DataFrame:
    """Return recruiter records as a string-only DataFrame."""
    return _frame(PATHS.recruiters)


def load_history() -> pd.DataFrame:
    """Return email history as a string-only DataFrame."""
    return _frame(PATHS.history)


def load_suppression(*, create: bool = True) -> set[str]:
    """Return the lower-cased suppressed addresses."""
    return {value.strip().lower() for value in _frame(PATHS.suppression, create=create).get("email", []) if value.strip()}


def _normalise_row(row: dict[str, Any], columns: list[str]) -> dict[str, str]:
    """Project a row onto a canonical schema and normalize user-entered text."""
    defaults = {"followup_count": "0", "replied": "0"} if columns is HISTORY_COLUMNS else {}
    result = {key: str(row.get(key, defaults.get(key, "")) if row.get(key, defaults.get(key, "")) is not None else "") for key in columns}
    for key in ("recruiter_email", "email"):
        if key in result:
            result[key] = result[key].strip().lower()
    for key in ("recruiter_name", "role"):
        if key in result:
            result[key] = collapse_ws(result[key])
    if "recruiter_name" in result:
        result["recruiter_name"] = result["recruiter_name"][:120]
    if "job_description" in result:
        result["job_description"] = result["job_description"].replace("\r\n", "\n").replace("\r", "\n")
    if "email_sent_status" in result:
        allowed = _HISTORY_STATUS if columns is HISTORY_COLUMNS else _STATUS
        if result["email_sent_status"] not in allowed:
            raise ValueError(f"invalid email_sent_status: {result['email_sent_status']}")
    return result


def insert_recruiter(row: dict[str, Any]) -> bool:
    """Insert a discovered recruiter unless candidate-specific duplicate rules reject it."""
    item = _normalise_row(row, RECRUITER_COLUMNS)
    if item["email_sent_status"] not in {"pending", "mismatched_role"}:
        raise ValueError("new recruiter rows must start as pending or mismatched_role")
    if not item["candidate_key"]:
        raise ValueError("candidate_key is required for new recruiter rows")
    from text_utils import is_valid_email
    if not is_valid_email(item["recruiter_email"]):
        raise ValueError("recruiter_email is invalid or is a blocked address")
    with file_lock("csv"):
        _, recruiters = _read_rows(PATHS.recruiters)
        _, history = _read_rows(PATHS.history)
        email, candidate, url = item["recruiter_email"], item["candidate_key"], item["post_url"]
        if any(r.get("candidate_key", "") == candidate and r.get("post_url", "") == url for r in recruiters):
            return False
        if item["email_sent_status"] != "mismatched_role":
            if any(r.get("candidate_key", "") == candidate and r.get("recruiter_email", "").lower() == email
                   and r.get("email_sent_status") == "pending" for r in recruiters):
                return False
            if any(r.get("candidate", "") == candidate and r.get("recruiter_email", "").lower() == email
                   and r.get("email_sent_status") == "sent" for r in history):
                return False
        _atomic_write(PATHS.recruiters, _columns(PATHS.recruiters), recruiters + [item])
        return True


def set_recruiter_status(candidate_key: str, email: str, post_url: str, status: str) -> bool:
    """Update the matching candidate recruiter row status and return whether it existed."""
    if status not in _STATUS:
        raise ValueError(f"invalid recruiter status: {status}")
    with file_lock("csv"):
        header, rows = _read_rows(PATHS.recruiters)
        found = False
        transitions: list[tuple[str, str]] = []
        for row in rows:
            if row.get("candidate_key", "") == candidate_key and row.get("recruiter_email", "").lower() == email.lower() and row.get("post_url", "") == post_url:
                current = row.get("email_sent_status", "")
                allowed = {"pending": {"sent", "failed", "mismatched_role"},
                           "failed": {"pending"},
                           "sent": set(), "mismatched_role": set()}
                if status == current:
                    found = True
                elif status in allowed.get(current, set()):
                    row["email_sent_status"] = status
                    found = True
                    transitions.append((current, status))
                else:
                    raise ValueError(f"invalid recruiter status transition: {current} -> {status}")
        if found:
            _atomic_write(PATHS.recruiters, header, rows)
            for old, new in transitions:
                logger.info("Recruiter status changed candidate=%s recruiter=%s post=%s from=%s to=%s",
                            candidate_key, email.lower(), post_url, old, new)
        return found


def append_history(row: dict[str, Any]) -> None:
    """Append one durable history record while holding the CSV mutation lock."""
    item = _normalise_row(row, HISTORY_COLUMNS)
    if item["followup_count"] not in {"0", "1"} or item["replied"] not in {"0", "1"}:
        raise ValueError("history followup_count and replied must be 0 or 1")
    if item["email_sent_status"] == "failed" and (item["message_id"] or item["followup_count"] != "0" or item["replied"] != "0"):
        raise ValueError("failed history rows cannot contain a message id, follow-up, or reply")
    if item["email_sent_status"] == "sent" and not item["message_id"]:
        raise ValueError("sent history rows require a Message-ID")
    with file_lock("csv"):
        header, rows = _read_rows(PATHS.history)
        rows.append(item)
        _atomic_write(PATHS.history, header, rows)


def update_history(message_id: str, **fields: Any) -> bool:
    """Update fields on history rows matching a stored message identifier."""
    allowed = {"followup_count", "last_followup_at", "replied"}
    if invalid := set(fields) - allowed:
        raise ValueError(f"unsupported history fields: {', '.join(sorted(invalid))}")
    with file_lock("csv"):
        header, rows = _read_rows(PATHS.history)
        changed = False
        for row in rows:
            if row.get("message_id") == message_id:
                if row.get("email_sent_status") != "sent":
                    raise ValueError("only sent history rows can be updated")
                for flag in ("followup_count", "replied"):
                    if flag in fields:
                        old = row.get(flag, "0") or "0"
                        new = str(fields[flag])
                        if old not in {"0", "1"} or new not in {"0", "1"} or (old == "1" and new != "1"):
                            raise ValueError(f"{flag} can transition only once from 0 to 1")
                for key, value in fields.items():
                    row[key] = str(value)
                changed = True
        if changed:
            _atomic_write(PATHS.history, header, rows)
        return changed


def mark_replied(message_id: str) -> bool:
    """Mark one history message as replied."""
    return update_history(message_id, replied="1")


def add_suppression(email: str, reason: str, source: str = "") -> bool:
    """Add a lower-cased address to the global do-not-contact list."""
    normalized = email.strip().lower()
    if not normalized:
        raise ValueError("email must not be empty")
    from text_utils import is_valid_email
    if not is_valid_email(normalized, allow_configured=True):
        raise ValueError("email is invalid")
    if reason not in {"opt_out_reply", "manual", "bounce"}:
        raise ValueError("reason must be opt_out_reply, manual, or bounce")
    with file_lock("csv"):
        header, rows = _read_rows(PATHS.suppression)
        if any(row.get("email", "").lower() == normalized for row in rows):
            return False
        rows.append({"email": normalized, "reason": collapse_ws(reason), "added_at": ts(), "source": source})
        _atomic_write(PATHS.suppression, header, rows)
        return True


def is_suppressed(email: str, *, create: bool = True) -> bool:
    """Check an address against the global suppression list."""
    return email.strip().lower() in load_suppression(create=create)


def already_contacted(candidate_key: str, email: str, *, create: bool = True) -> bool:
    """Check for a successful prior send to the candidate and address."""
    history = _frame(PATHS.history, create=create)
    return bool(((history["candidate"] == candidate_key) &
                 (history["recruiter_email"].str.lower() == email.strip().lower()) &
                 (history["email_sent_status"] == "sent")).any())


def count_sent_today(today: date | None = None) -> int:
    """Count successful initial and follow-up sends recorded for the local date."""
    day = (today or now().date()).isoformat()
    frame = load_history()
    return sum(1 for stamp, status in zip(frame.get("timestamp", []), frame.get("email_sent_status", []))
               if stamp[:10] == day and status == "sent") + sum(
        1 for stamp in frame.get("last_followup_at", []) if stamp[:10] == day)
