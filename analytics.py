"""Offline HTML analytics derived from the project CSV files."""
from __future__ import annotations
import html
import os
import tempfile
import webbrowser
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
import pandas as pd
from config import PATHS
from csv_store import load_history, load_recruiters
from utils import now
from followup_sender import find_eligible


def _count(frame: pd.DataFrame, column: str, value: str) -> int:
    """Count exact string values in a DataFrame column."""
    return int((frame.get(column, pd.Series(dtype=str)) == value).sum())


def compute_stats(recruiters: pd.DataFrame, history: pd.DataFrame, today: date | None = None) -> dict[str, Any]:
    """Calculate headline, time-series, candidate, and role metrics."""
    day = today or now().date()
    sent = history[history.get("email_sent_status", pd.Series(dtype=str)) == "sent"]
    failed = history[history.get("email_sent_status", pd.Series(dtype=str)) == "failed"]
    replies = sent[sent.get("replied", pd.Series(dtype=str)) == "1"]
    sent_count = len(sent)
    followups = sent[sent.get("followup_count", pd.Series(dtype=str)) .isin(["1"])]
    reply_rate = round(len(replies) * 100 / sent_count, 1) if sent_count else None
    success_rate = round(sent_count * 100 / (sent_count + len(failed)), 1) if sent_count + len(failed) else None
    daily = Counter()
    for stamp in sent.get("timestamp", []):
        if stamp[:10]: daily[stamp[:10]] += 1
    sent_per_day = [{"date": (day - timedelta(days=13 - index)).isoformat(),
                     "count": daily[(day - timedelta(days=13 - index)).isoformat()]} for index in range(14)]
    statuses = {name: _count(recruiters, "email_sent_status", name) for name in ("pending", "sent", "failed", "mismatched_role")}
    candidates = sorted((set(recruiters.get("candidate_key", pd.Series(dtype=str))) |
                         set(history.get("candidate", pd.Series(dtype=str)))) - {""})
    by_candidate = []
    for key in candidates:
        rc = recruiters[recruiters.get("candidate_key", pd.Series(dtype=str)) == key]
        hc = history[history.get("candidate", pd.Series(dtype=str)) == key]
        sh = hc[hc.get("email_sent_status", pd.Series(dtype=str)) == "sent"]
        rp = sh[sh.get("replied", pd.Series(dtype=str)) == "1"]
        by_candidate.append({"key": key, "discovered": len(rc), "pending": _count(rc, "email_sent_status", "pending"),
            "sent": len(sh), "failed": _count(hc, "email_sent_status", "failed"), "replied": len(rp),
            "reply_rate": round(100 * len(rp) / len(sh), 1) if len(sh) else None})
    roles = sorted((set(recruiters.get("role", pd.Series(dtype=str))) |
                    set(history.get("role", pd.Series(dtype=str)))) - {""})
    by_role = []
    for role in roles:
        rc = recruiters[recruiters.get("role", pd.Series(dtype=str)) == role]
        hc = history[history.get("role", pd.Series(dtype=str)) == role]
        sh = hc[hc.get("email_sent_status", pd.Series(dtype=str)) == "sent"]
        rp = sh[sh.get("replied", pd.Series(dtype=str)) == "1"]
        by_role.append({"role": role, "discovered": len(rc), "pending": _count(rc, "email_sent_status", "pending"),
            "sent": len(sh), "failed": _count(hc, "email_sent_status", "failed"), "replied": len(rp),
            "reply_rate": round(100 * len(rp) / len(sh), 1) if len(sh) else None})
    eligible = len(find_eligible(day))
    return {"discovered": len(recruiters), "pending": statuses["pending"], "sent": sent_count,
        "failed": statuses["failed"], "replies": len(replies), "reply_rate": reply_rate,
        "success_rate": success_rate, "attempted": len(history), "unique_contacted": sent.get("recruiter_email", pd.Series(dtype=str)).str.lower().nunique(),
        "followups_sent": len(followups), "replies_after_followup_approx": len(followups[followups.get("replied", pd.Series(dtype=str)) == "1"]),
        "eligible_now": eligible, "sent_per_day": sent_per_day, "by_candidate": by_candidate,
        "by_role": by_role, "statuses": statuses}


def _pct(value: Any) -> str:
    """Format an optional percentage for HTML display."""
    return "—" if value is None else f"{value:.1f}%"


def _table(rows: list[dict], keys: list[tuple[str, str]]) -> str:
    """Render an escaped, accessible data table."""
    header = "".join(f"<th>{html.escape(label)}</th>" for label, _ in keys)
    body = "".join("<tr>" + "".join(f"<td>{html.escape(_pct(row.get(key)) if key == 'reply_rate' else str(row.get(key, '—')))}</td>" for _, key in keys) + "</tr>" for row in rows)
    return f"<table><thead><tr>{header}</tr></thead><tbody>{body or '<tr><td colspan=\"8\">No data</td></tr>'}</tbody></table>"


def render_html(stats: dict, generated_at: datetime) -> str:
    """Render a self-contained, escaped dark analytics dashboard with inline SVG."""
    labels = [item["date"][5:] for item in stats["sent_per_day"]]
    values = [item["count"] for item in stats["sent_per_day"]]
    maximum = max(values, default=0) or 1
    bars = []
    for i, (label, value) in enumerate(zip(labels, values)):
        height = max(1, 150 * value / maximum) if value else 0
        x = 42 + i * 48
        bars.append(f'<rect x="{x}" y="{180-height:.1f}" width="28" height="{height:.1f}" rx="3" fill="#58a6ff"/><text x="{x+14}" y="{174-height:.1f}" text-anchor="middle">{value}</text><text x="{x+14}" y="204" text-anchor="middle">{html.escape(label)}</text>')
    cards = [("Discovered", stats["discovered"]), ("Pending", stats["pending"]), ("Sent", stats["sent"]),
             ("Failed", stats["failed"]), ("Replies", stats["replies"]), ("Reply rate", _pct(stats["reply_rate"])),
             ("Follow-ups sent", stats["followups_sent"]), ("Eligible now", stats["eligible_now"])]
    card_html = "".join(f'<article><span>{html.escape(str(label))}</span><strong>{html.escape(str(value))}</strong></article>' for label, value in cards)
    candidate_table = _table(stats["by_candidate"], [("Candidate", "key"), ("Discovered", "discovered"), ("Pending", "pending"), ("Sent", "sent"), ("Failed", "failed"), ("Replied", "replied"), ("Reply rate", "reply_rate")])
    role_table = _table(stats["by_role"], [("Role", "role"), ("Discovered", "discovered"), ("Pending", "pending"), ("Sent", "sent"), ("Failed", "failed"), ("Replied", "replied"), ("Reply rate", "reply_rate")])
    breakdown = _table([{"status": k, "count": v} for k, v in stats["statuses"].items()], [("Status", "status"), ("Count", "count")])
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'"><meta name="viewport" content="width=device-width,initial-scale=1"><title>C2C Outreach Analytics</title><style>
*{{box-sizing:border-box}}body{{margin:0;padding:32px;background:#0e1116;color:#e6edf3;font:15px system-ui,sans-serif}}main{{max-width:1180px;margin:auto}}h1,h2{{margin:0 0 14px}}h2{{font-size:18px}}.muted,article span{{color:#8b949e}}.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:12px;margin:24px 0}}article,section{{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:18px}}article span,article strong{{display:block}}article strong{{font-size:27px;margin-top:8px}}section{{margin:16px 0;overflow:auto}}table{{width:100%;border-collapse:collapse}}th,td{{padding:9px 12px;text-align:left;border-bottom:1px solid #30363d}}th{{color:#8b949e}}svg{{width:100%;max-width:720px;height:auto}}svg text{{fill:#8b949e;font:11px system-ui,sans-serif}}.accent{{color:#58a6ff}}</style></head><body><main><h1>C2C Outreach Analytics</h1><p class="muted">Generated {html.escape(generated_at.strftime('%Y-%m-%d %H:%M:%S'))} · {stats['attempted']} email attempts · success rate {_pct(stats['success_rate'])}</p><div class="grid">{card_html}</div><section><h2>Sent per day</h2><svg viewBox="0 0 720 220" role="img" aria-label="Sent per day for the last 14 days"><line x1="35" y1="180" x2="710" y2="180" stroke="#30363d"/>{''.join(bars)}</svg></section><section><h2>Per candidate</h2>{candidate_table}</section><section><h2>Per role</h2>{role_table}</section><section><h2>Recruiter status breakdown</h2>{breakdown}</section></main></body></html>'''


def generate_report(open_browser: bool = False) -> Path:
    """Load CSV data, atomically write the offline HTML report, and optionally open it."""
    stats = compute_stats(load_recruiters(), load_history())
    content = render_html(stats, now())
    PATHS.report.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", delete=False,
                                         dir=PATHS.report.parent, suffix=".tmp") as stream:
            temp = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, PATHS.report)
    finally:
        if temp and temp.exists(): temp.unlink()
    if open_browser: webbrowser.open(PATHS.report.as_uri())
    return PATHS.report
