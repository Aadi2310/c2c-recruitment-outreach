"""Focused checks for pure helpers, configuration masking, and candidate data."""
from datetime import date, datetime
import pytest
import config
from utils import collapse_ws, imap_date, parse_ts, sanitize_header, slug, ts


def test_time_text_helpers():
    assert ts(datetime(2026, 12, 10, 1, 2, 3)) == "2026-12-10 01:02:03"
    assert parse_ts("bad") is None
    assert imap_date(date(2027, 1, 1)) == "01-Jan-2027"
    assert slug("Café & React!") == "cafe-react"
    assert collapse_ws("a\n  b") == "a b"
    assert sanitize_header("a\r\nb\x00") == "ab"


def test_require_reports_all_missing(monkeypatch):
    monkeypatch.delenv("GMAIL_EMAIL", raising=False)
    monkeypatch.delenv("GMAIL_APP_PASSWORD", raising=False)
    with pytest.raises(config.ConfigError) as error:
        config.require("GMAIL_EMAIL", "GMAIL_APP_PASSWORD")
    assert "GMAIL_EMAIL" in str(error.value)
    assert "GMAIL_APP_PASSWORD" in str(error.value)


def test_placeholders_and_password_mask(monkeypatch):
    monkeypatch.setenv("GMAIL_EMAIL", "person@example.com")
    with pytest.raises(config.ConfigError):
        config.require("GMAIL_EMAIL")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "abcd efgh-ijkl mnop")
    config.get_settings.cache_clear()
    settings = config.get_settings()
    assert settings.gmail_app_password == "abcdefghijklmnop"
    assert "abcdefghijklmnop" not in repr(settings)
    config.get_settings.cache_clear()


def test_lock_releases_after_exception(tmp_path, monkeypatch):
    import lock_util
    monkeypatch.setattr(lock_util, "PATHS", type("P", (), {"scratch": tmp_path, "recruiters": tmp_path / "r.csv"})())
    with pytest.raises(RuntimeError):
        with lock_util.file_lock("csv"):
            raise RuntimeError("test")
    assert not (tmp_path / ".csv.lock").exists()


def test_logging_redacts_configured_secrets(monkeypatch):
    import logging
    from logging_setup import SecretRedactionFilter
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "private-password")
    record = logging.LogRecord("test", logging.ERROR, "", 1, "credential=%s", ("private-password",), None)
    assert SecretRedactionFilter().filter(record)
    assert "private-password" not in record.getMessage()
    assert "***" in record.getMessage()


def test_keywords_respect_boundaries():
    from jd_keywords import find_keywords
    assert "Java" not in find_keywords("JavaScript Engineer", ["Java"])
    assert find_keywords("C++ and C# with .NET and Node.js", ["C++", "C#", ".NET", "Node.js"]) == ["C++", "C#", ".NET", "Node.js"]


def test_email_extraction_and_canonicalization():
    from text_utils import extract_emails, canonicalize_post_url
    # example.com is intentionally blocked as a placeholder domain by is_valid_email.
    assert extract_emails("Reach Jane [at] Acme [dot] net") == ["jane@acme.net"]
    assert canonicalize_post_url("https://www.linkedin.com/feed/update/urn:li:activity:123?x=1") == "https://www.linkedin.com/feed/update/urn:li:activity:123/"


def test_linkedin_query_matches_reference_exclusions():
    from linkedin_scraper import build_query
    assert build_query("Data Analyst", ["bench", "sales", "hotlist", "W2", "fulltime"]) == (
        '"Data Analyst" C2C -bench -sales -hotlist -W2 -fulltime')


def test_linkedin_post_fields_include_profile_and_visible_details():
    from bs4 import BeautifulSoup
    from linkedin_scraper import _extract_post_fields
    soup = BeautifulSoup('<a href="/in/jordan-recruiter">Jordan Lee</a><div>Account Manager at Sira Consulting</div>', "html.parser")
    fields = _extract_post_fields(soup,
        "Jordan Lee\nAccount Manager at Sira Consulting\nURGENT HIRING – DATA ANALYST\nLocation: New York, NY\nSkills: Python, SQL, Tableau\nC2C contract",
        "Data Analyst", "https://www.linkedin.com/feed/update/urn:li:activity:123/",
        "https://www.linkedin.com/in/jordan-recruiter")
    assert fields["company"] == "Sira Consulting"
    assert fields["job_title"] == "URGENT HIRING – DATA ANALYST"
    assert fields["skills"] == "Python, SQL, Tableau"
    assert fields["us_based"] == "true"
    assert fields["real_url"] == "true"


@pytest.mark.parametrize(("text", "expected"), [
    ("Hiring React Developer, Location: Dallas, TX, C2C contract, 6 months+", (True, "ok")),
    ("Urgent need Frontend Engineer, Remote USA, Corp to Corp, send resumes", (True, "ok")),
    ("Role: UI Developer (React), Austin TX 78701, contract C2C", (True, "ok")),
    ("Position: React Developer. Location: Pune, India. C2C", (False, "non_us")),
    ("Hiring React Developer, Toronto, Canada, contract", (False, "non_us")),
    ("Hiring React Developer, 100% remote, contract C2C", (False, "non_us")),
    ("My consultant is available on my bench: React Developer, 8 years, H1B", (False, "bench")),
    ("Hotlist: available consultants React, Java, QA", (False, "bench")),
    ("Looking for DevOps Engineer, Charlotte, NC, C2C contract", (False, "mismatched_role")),
    ("Hiring now. Title: QA Automation Engineer, Seattle, WA, contract C2C", (False, "mismatched_role")),
    ("Hiring Salesforce Developer, Chicago, IL, C2C", (False, "mismatched_role")),
    ("Hiring React Developer, Albuquerque, New Mexico, C2C", (True, "ok")),
    ("Hiring React Developer, Phoenix AZ. Full-time permanent employees only.", (False, "excluded_keyword")),
    ("Happy Diwali everyone! Wishing you joy", (False, "not_job")),
    ("Hiring React Developer, Location: Portland, OR 97201, C2C", (True, "ok")),
    ("Hiring React Developer. Skills, OR equivalent experience. Contract C2C", (False, "non_us")),
    ("Hiring Frontend Engineer, London UK, C2C contract", (False, "non_us")),
    ("Hiring Full Stack Developer, Dallas TX, C2C contract", (True, "ok")),
    ("Hiring Java Full Stack Developer, Dallas TX, C2C contract", (False, "mismatched_role")),
    ("Hiring React Developer, Atlanta, GA, contract C2C. Note: our team also sits in Bangalore.", (False, "non_us")),
])
def test_strict_filter_fixtures(text, expected):
    from linkedin_scraper import matches_strict_filter
    result = matches_strict_filter(text, "jane_doe", "React Developer")
    assert (result.ok, result.reason) == expected


def test_explicit_w2_only_overrides_c2c_mentions():
    from linkedin_scraper import matches_strict_filter
    rejected = matches_strict_filter(
        "Hiring React Developer, Charlotte, NC. W2-only; no C2C accepted. #C2C",
        "jane_doe", "React Developer")
    accepted = matches_strict_filter(
        "Job Opportunity: React Developer, Atlanta, GA. Both W2 and C2C options available.",
        "jane_doe", "React Developer")
    assert (rejected.ok, rejected.reason) == (False, "not_c2c")
    assert (accepted.ok, accepted.reason) == (True, "ok")


def test_linkedin_login_detection_uses_session_cookie_but_rejects_challenges():
    from linkedin_login import _logged_in

    class Page:
        def __init__(self, url): self.url = url

        def locator(self, selector):
            raise RuntimeError("navigation selector unavailable")

    class Context:
        def __init__(self, cookies): self._cookies = cookies
        def cookies(self): return self._cookies

    valid = Context([{"name": "li_at", "value": "session-cookie"}])
    empty = Context([])
    assert _logged_in(Page("https://www.linkedin.com/feed/"), valid)
    assert not _logged_in(Page("https://www.linkedin.com/checkpoint/challenge/"), valid)
    assert not _logged_in(Page("https://www.linkedin.com/feed/"), empty)
    assert not _logged_in(Page("https://linkedin.com.attacker.example/feed/"), valid)


def test_csv_store_dedup_and_suppression(tmp_path, monkeypatch):
    import csv_store
    import lock_util
    from types import SimpleNamespace
    paths = SimpleNamespace(recruiters=tmp_path / "recruiters.csv", history=tmp_path / "email_sent_history.csv",
                            suppression=tmp_path / "suppression_list.csv", backups=tmp_path / "backups",
                            scratch=tmp_path / "scratch")
    monkeypatch.setattr(csv_store, "PATHS", paths)
    monkeypatch.setattr(lock_util, "PATHS", paths)
    row = {"recruiter_name": " Jane  Doe ", "recruiter_email": "JANE@ACME.NET", "role": " React  Developer ",
           "post_url": "https://www.linkedin.com/feed/update/urn:li:activity:7/", "job_description": "A\r\npost",
           "email_sent_status": "pending", "timestamp": "2026-12-10 00:00:00", "candidate_key": "jane_doe"}
    assert csv_store.insert_recruiter(row)
    assert not csv_store.insert_recruiter({**row, "post_url": "https://another-post"})
    assert csv_store.load_recruiters().iloc[0]["recruiter_name"] == "Jane Doe"
    assert csv_store.load_recruiters().iloc[0]["job_description"] == "A\npost"
    assert csv_store.add_suppression("STOP@ACME.NET", "manual")
    assert csv_store.is_suppressed("stop@acme.net")
    assert csv_store.set_recruiter_status("jane_doe", "jane@acme.net", row["post_url"], "failed")
    with pytest.raises(ValueError):
        csv_store.set_recruiter_status("jane_doe", "jane@acme.net", row["post_url"], "sent")
    assert csv_store.set_recruiter_status("jane_doe", "jane@acme.net", row["post_url"], "pending")
    assert csv_store.set_recruiter_status("jane_doe", "jane@acme.net", row["post_url"], "sent")
    with pytest.raises(ValueError):
        csv_store.set_recruiter_status("jane_doe", "jane@acme.net", row["post_url"], "failed")


def test_csv_migration_keeps_backup(tmp_path, monkeypatch):
    import csv_store
    import lock_util
    from types import SimpleNamespace
    paths = SimpleNamespace(recruiters=tmp_path / "recruiters.csv", history=tmp_path / "email_sent_history.csv",
                            suppression=tmp_path / "suppression_list.csv", backups=tmp_path / "backups",
                            scratch=tmp_path / "scratch")
    monkeypatch.setattr(csv_store, "PATHS", paths)
    monkeypatch.setattr(lock_util, "PATHS", paths)
    paths.recruiters.write_text("recruiter_email,role,email_sent_status\na@acme.net,React,pending\n", encoding="utf-8")
    loaded = csv_store.load_recruiters()
    assert "candidate_key" in loaded.columns
    assert loaded.iloc[0]["candidate_key"] == ""
    assert list(paths.backups.glob("recruiters.csv.*.bak"))


def test_sent_history_mutable_flags_are_one_way(tmp_path, monkeypatch):
    import csv_store
    import lock_util
    from types import SimpleNamespace
    paths = SimpleNamespace(recruiters=tmp_path / "recruiters.csv", history=tmp_path / "email_sent_history.csv",
                            suppression=tmp_path / "suppression_list.csv", backups=tmp_path / "backups",
                            scratch=tmp_path / "scratch")
    monkeypatch.setattr(csv_store, "PATHS", paths)
    monkeypatch.setattr(lock_util, "PATHS", paths)
    csv_store.append_history({"recruiter_email": "recruiter@agency.net", "candidate": "jane_doe",
        "email_sent_status": "sent", "timestamp": "2026-12-10 00:00:00", "message_id": "<id@agency.net>"})
    assert csv_store.update_history("<id@agency.net>", followup_count="1", last_followup_at="2026-12-10 12:00:00")
    assert csv_store.mark_replied("<id@agency.net>")
    with pytest.raises(ValueError):
        csv_store.update_history("<id@agency.net>", followup_count="0")
    with pytest.raises(ValueError):
        csv_store.update_history("<id@agency.net>", email_sent_status="failed")


def test_empty_analytics_report_is_self_contained(monkeypatch):
    import pandas as pd
    import analytics
    monkeypatch.setattr(analytics, "find_eligible", lambda today=None: [])
    compute_stats, render_html = analytics.compute_stats, analytics.render_html
    stats = compute_stats(pd.DataFrame(), pd.DataFrame(), date(2026, 12, 10))
    rendered = render_html(stats, datetime(2026, 12, 10, 12, 0))
    assert "Content-Security-Policy" in rendered
    assert "Sent per day" in rendered
    assert "https://" not in rendered


def test_test_mode_never_opens_smtp(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import csv_store
    import lock_util
    import gmail_sender
    import config
    from resume_customizer import CustomizeResult
    monkeypatch.setenv("GMAIL_EMAIL", "operator@gmail.net")
    config.get_settings.cache_clear()
    paths = SimpleNamespace(recruiters=tmp_path / "recruiters.csv", history=tmp_path / "email_sent_history.csv",
                            suppression=tmp_path / "suppression_list.csv", backups=tmp_path / "backups",
                            scratch=tmp_path / "scratch", outbox_test=tmp_path / "outbox_test")
    monkeypatch.setattr(csv_store, "PATHS", paths)
    monkeypatch.setattr(lock_util, "PATHS", paths)
    monkeypatch.setattr(gmail_sender, "PATHS", paths)
    attachment = tmp_path / "resume.pdf"
    attachment.write_bytes(b"mock pdf")
    monkeypatch.setattr(gmail_sender, "customize_resume", lambda *args: CustomizeResult(
        attachment, tmp_path / "resume.docx", True, "fake", ["summary"], [], "React JavaScript"))
    monkeypatch.setattr(gmail_sender, "open_smtp", lambda: (_ for _ in ()).throw(AssertionError("SMTP opened in Test mode")))
    record = {"recruiter_name": "Alex Recruiter", "recruiter_email": "alex@agency.net", "role": "React Developer",
              "post_url": "post1", "job_description": "Hiring React Developer in Dallas, TX for a C2C contract.",
              "email_sent_status": "pending", "timestamp": "2026-12-10 00:00:00", "candidate_key": "jane_doe"}
    result = gmail_sender.send_batch("jane_doe", [record], mode="test", limit_remaining=3)
    assert result.test_written == 1
    assert len(list(paths.outbox_test.glob("*.eml"))) == 1
    assert "Bcc:" not in next(paths.outbox_test.glob("*.eml")).read_text(encoding="utf-8")
    assert not paths.history.exists()
    assert not paths.suppression.exists()
    config.get_settings.cache_clear()


def test_resume_sections_preserve_table_labels_and_run_style():
    from docx import Document
    from docx.shared import Pt
    from client_config import get_candidate
    from resume_customizer import apply_rewrite, extract_sections
    doc = Document()
    doc.add_heading("Professional Summary", level=1)
    paragraph = doc.add_paragraph()
    run = paragraph.add_run("Experienced engineer with proven delivery, collaboration, and product results.")
    run.bold = True
    run.font.name = "Arial"
    run.font.size = Pt(11)
    doc.add_heading("Experience", level=1)
    doc.add_paragraph("Built reusable React interfaces and JavaScript applications for customer facing products with measurable adoption.")
    doc.add_heading("Technical Skills", level=1)
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Frontend"
    table.cell(0, 1).text = "React, JavaScript, CSS"
    sections = extract_sections(doc, get_candidate("jane_doe"))
    assert len(sections.summary) == len(sections.paragraphs) == len(sections.skills) == 1
    p = sections.summary[0].paragraph
    ppr = p._p.pPr.xml if p._p.pPr is not None else None
    run_style = (p.runs[0].font.name, p.runs[0].font.size, p.runs[0].bold)
    rewrite = {"rewritten_summary": "Experienced engineer with proven delivery, collaboration, and product outcomes.",
        "rewritten_paragraphs": [sections.paragraphs[0].body], "rewritten_skills": [sections.skills[0].body]}
    apply_rewrite(sections, rewrite, {"summary", "paragraphs", "skills"})
    assert (p._p.pPr.xml if p._p.pPr is not None else None) == ppr
    assert (p.runs[0].font.name, p.runs[0].font.size, p.runs[0].bold) == run_style
    assert table.cell(0, 0).text == "Frontend"
