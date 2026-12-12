"""Read-only LinkedIn job-post discovery and deterministic content filtering."""
from __future__ import annotations
import logging
import hashlib
import random
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from urllib.parse import quote_plus, urljoin

from client_config import get_candidate, exclusion_terms, search_exclusion_terms
from config import PATHS, get_settings
from jd_keywords import domain_tags
from text_utils import canonicalize_post_url, extract_emails, extract_recruiter_name
from utils import ts
from errors import ScrapeBlocked, SessionExpired

logger = logging.getLogger(__name__)
ALLOW_UNSPECIFIED_REMOTE = False
LINKEDIN_SELECTORS = {
    # Keep the legacy classes as fallbacks; recent LinkedIn pages use a
    # semantic list item with a "Feed post" heading instead of stable classes.
    "results": 'div.feed-shared-update-v2, div.occludable-update, [role="listitem"]:has(h2:has-text("Feed post"))',
    "show_more": "button:has-text('Show more results')",
    "see_more": ("button:has-text('see more')", "button:has-text('...more')", "button:has-text('…more')"),
    "profile_links": 'a[href*="/in/"]',
    "mailto_links": 'a[href^="mailto:"]',
    "login_url_parts": ("/login",),
    "challenge_url_parts": ("/checkpoint", "/authwall", "/uas/"),
    "challenge_text": ("unusual activity", "verify you are human"),
}
BENCH_PHRASES = ["on my bench", "my bench", "bench sales", "available consultants", "consultant available",
"consultants available", "candidate available", "candidates available", "marketing my consultant",
"marketing my consultants", "our consultants", "hotlist", "hot list", "open to c2c", "available for c2c",
"looking for c2c opportunit", "looking for new opportunit", "#opentowork", "send me your requirements",
"share your requirements", "please find the resume", "attached resume of"]
NON_US_RE = re.compile(r"\b(?:india|pune|noida|bangalore|bengaluru|hyderabad|chennai|mumbai|gurgaon|gurugram|delhi|kolkata|ahmedabad|canada|toronto|vancouver|mississauga|calgary|ottawa|montreal|united kingdom|london|australia|sydney|melbourne|germany|berlin|philippines|manila|mexico|singapore|dubai|uae|pakistan|karachi|lahore|poland|romania|brazil|argentina)\b", re.I)
US_STATES = ["alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware", "florida", "georgia", "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine", "maryland", "massachusetts", "michigan", "minnesota", "mississippi", "missouri", "montana", "nebraska", "nevada", "new hampshire", "new jersey", "new mexico", "new york", "north carolina", "north dakota", "ohio", "oklahoma", "oregon", "pennsylvania", "rhode island", "south carolina", "south dakota", "tennessee", "texas", "utah", "vermont", "virginia", "west virginia", "wisconsin", "wyoming", "district of columbia"]
STATE_ABBR = set("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split())
AMBIGUOUS_ABBR = {"OR", "IN", "OK", "ME", "HI", "OH", "DE", "ID", "AS"}
US_CITIES = ["New York", "Los Angeles", "Chicago", "Houston", "Phoenix", "Philadelphia", "San Antonio", "San Diego", "Dallas", "San Jose", "Austin", "Jacksonville", "Fort Worth", "Columbus", "Charlotte", "San Francisco", "Indianapolis", "Seattle", "Denver", "Boston", "Nashville", "Detroit", "Oklahoma City", "Portland", "Las Vegas", "Memphis", "Louisville", "Baltimore", "Milwaukee", "Albuquerque", "Tucson", "Sacramento", "Kansas City", "Atlanta", "Omaha", "Raleigh", "Miami", "Minneapolis", "Tampa", "Plano", "Irving", "Pittsburgh", "Cincinnati", "St. Louis", "Cleveland", "Salt Lake City", "Orlando", "Reston", "McLean", "Jersey City", "Newark", "Princeton", "Richmond", "Santa Clara", "Sunnyvale", "Mountain View", "Redmond", "Bellevue"]


@dataclass
class ScrapedPost:
    """Recruiter and job details extracted from one LinkedIn post."""
    recruiter_name: str
    recruiter_email: str
    post_url: str
    job_description: str
    matched_role: str


@dataclass
class FilterResult:
    """Outcome and stable reason code for one post's strict filter evaluation."""
    ok: bool
    reason: str


@dataclass
class ScrapeSummary:
    """Aggregate results from a candidate scrape."""
    posts_seen: int = 0
    saved_pending: int = 0
    saved_mismatched: int = 0
    rejected_bench: int = 0
    rejected_non_us: int = 0
    rejected_other: int = 0
    no_email: int = 0
    duplicates: int = 0
    already_contacted: int = 0
    per_role: dict[str, int] = field(default_factory=dict)
    saved_records: list[dict[str, str]] = field(default_factory=list)
    extracted_records: list[dict[str, str]] = field(default_factory=list)


def build_query(role: str, exclusions: list[str]) -> str:
    """Build the recent-post query shown in the reference workflow."""
    prefix = f'"{role}" C2C'
    terms = [f'-"{term}"' if " " in term else f"-{term}" for term in exclusions]
    while terms and len(prefix + " " + " ".join(terms)) > 500:
        terms.pop()
    if len(prefix) > 500:
        role = role[:max(1, 500 - len('"" C2C'))]
        prefix = f'"{role}" C2C'
    return prefix + (" " + " ".join(terms) if terms else "")


def build_search_url(query: str) -> str:
    """Build the LinkedIn recent content search URL for one encoded query."""
    return "https://www.linkedin.com/search/results/content/?keywords=" + quote_plus(query) + "&datePosted=%22past-24h%22&sortBy=%22date_posted%22&origin=FACETED_SEARCH"


def _has_us_evidence(text: str, in_location_line: bool = False) -> bool:
    """Apply positive US location signals to a body or explicit location line."""
    if re.search(r"(?i)(?<![A-Za-z])(?:USA|U\.S\.A\.?|U\.S\.?|united states|within the us|us citizens?|us only|us based|us work authorization)(?![A-Za-z])", text) or re.search(r"(?<![A-Za-z])US(?![A-Za-z])", text):
        return True
    for state in US_STATES:
        if state == "washington":
            if re.search(r"(?i)\bwashington\s*(?:,\s*DC|D\.C\.|state)\b", text): return True
        elif state == "georgia":
            if re.search(r"(?i)\bgeorgia\b", text) and re.search(r"(?i)(?:,\s*GA\b|\bAtlanta\b)", text): return True
        elif re.search(r"(?i)\b" + re.escape(state) + r"\b", text):
            return True
    state_alt = "|".join(sorted(STATE_ABBR, key=len, reverse=True))
    for match in re.finditer(r"\b[A-Z][A-Za-z.'-]*(?:\s+[A-Z][A-Za-z.'-]*){0,2},\s*(" + state_alt + r")\b(?!\s+[a-z])(?:\s+(\d{5}))?", text):
        abbr, zipcode = match.group(1), match.group(2)
        if abbr not in AMBIGUOUS_ABBR or zipcode or in_location_line:
            return True
    if re.search(r"\b(?:AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\s+\d{5}\b", text):
        return True
    return any(re.search(r"(?i)(?<!\w)" + re.escape(city) + r"(?!\w)", text) for city in US_CITIES)


def is_usa_job(text: str) -> bool:
    """Require affirmative US evidence and reject explicit non-US locations."""
    working = re.sub(r"(?i)new mexico", "", text)
    location = re.search(r"(?im)^\s*(?:job\s+|work\s+)?(?:location|loc|based in)\s*[:-]\s*(.{2,120})$", text)
    if location:
        return _has_us_evidence(location.group(1), in_location_line=True)
    if NON_US_RE.search(working) or re.search(r"(?<![A-Za-z])UK(?![A-Za-z])", text):
        return False
    if re.search(r"(?i)\bremote\b", text) and not _has_us_evidence(text) and not ALLOW_UNSPECIFIED_REMOTE:
        return False
    return _has_us_evidence(text)


def _declared_title(text: str) -> str:
    """Extract a labeled job title or best early role line for domain matching."""
    match = re.search(r"(?im)^\s*(?:job\s+title|title|role|position)\s*[:-]\s*(.{3,100})$", text)
    if match:
        return match.group(1)
    words = r"\b(?:developer|engineer|architect|analyst|consultant|programmer|administrator|lead|manager|specialist)\b"
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in lines[:15]:
        if re.search(r"(?i)\b(?:hiring|opening|position|job|need|seeking|role|requirement)\b", line) and re.search(words, line, re.I):
            return line[:160]
    for line in lines[:15]:
        if " at " not in line.lower() and re.search(words, line, re.I):
            return line[:160]
    return lines[0][:160] if lines else ""


def _extract_post_fields(soup, text: str, role: str, url: str, profile_url: str) -> dict[str, str]:
    """Extract displayable fields from a LinkedIn post without guessing missing values."""
    title = _declared_title(text)
    company = ""
    # LinkedIn author headings commonly contain name and a subtitle on the next line.
    for heading in soup.select("h1, h2, h3"):
        heading_text = heading.get_text(" ", strip=True)
        if heading_text and ("hiring" in heading_text.lower() or re.search(r"\b(?:analyst|developer|engineer|manager|consultant)\b", heading_text, re.I)):
            title = heading_text[:160]
            break
    for link in soup.select('a[href*="/company/"]'):
        value = link.get_text(" ", strip=True)
        if value:
            company = value[:160]
            break
    if not company:
        company_match = re.search(r"(?im)^\s*(?:company|client|end client)\s*[:-]\s*(.{2,120})$", text)
        if company_match:
            company = company_match.group(1).strip()[:160]
    if not company:
        company_match = re.search(r"(?im)^\s*[^\n]{2,100}?\s+at\s+([A-Z][^\n|·]{1,80})\s*$", text)
        if company_match:
            company = company_match.group(1).strip()[:160]
    skill_terms = ("Python", "Java", "SQL", "Salesforce", "CRM", "Tableau", "Power BI", "Excel", "AWS", "Azure",
                   "React", "JavaScript", "C#", ".NET", "Snowflake", "ETL", " data analysis ", " machine learning ")
    skills = list(dict.fromkeys(term.strip() for term in skill_terms
        if re.search(r"(?<!\w)" + re.escape(term.strip()) + r"(?!\w)", text, re.I)))
    real_url = bool(re.match(r"^https://(?:www\.)?linkedin\.com/in/[^/?#]+/?(?:[?#].*)?$", profile_url or "", re.I))
    return {"company": company, "job_title": title[:160], "skills": ", ".join(skills),
            "us_based": str(is_usa_job(text)).lower(), "recruiter_profile_url": profile_url,
            "real_url": str(real_url).lower(), "role": role}


def _result_cards(page):
    """Return post cards across old and newer LinkedIn layouts, with a broad DOM fallback."""
    primary = LINKEDIN_SELECTORS["results"]
    cards = page.locator(primary)
    if cards.count():
        return cards
    # LinkedIn frequently changes its feed classes. Activity URNs and feed-post
    # list items are more stable; article is a last-resort semantic fallback.
    fallback = page.locator('[data-urn*="activity"], [role="listitem"]:has(a[href*="/in/"]), article:has(a[href*="/in/"])')
    return fallback


def _cards_have_authors(cards) -> bool:
    """Check whether result cards have hydrated recruiter profile links."""
    try:
        return cards.locator('a[href*="/in/"]').count() > 0
    except Exception:
        return False


def matches_strict_filter(text: str, candidate_key: str, role: str) -> FilterResult:
    """Apply ordered bench, US location, job/C2C/exclusion, then domain checks."""
    collapsed = " ".join(text.lower().split())
    if any(phrase in collapsed for phrase in BENCH_PHRASES):
        return FilterResult(False, "bench")
    # Some posts contain C2C in hashtags or rate cards while stating that the
    # actual opening is W2-only. Honor the explicit engagement restriction.
    w2_only = re.search(r"(?i)\b(?:w\s*[- ]?2\s*[- ]?only|only\s+(?:on\s+)?w\s*[- ]?2)\b", text)
    c2c_denied = re.search(
        r"(?i)\b(?:no|not\s+(?:accepted|considered))\s+(?:corp\s*[- ]?to\s*[- ]?corp|corp\s*2\s*corp|c2c)\b",
        text,
    )
    if w2_only or c2c_denied:
        return FilterResult(False, "not_c2c")
    terms = exclusion_terms(candidate_key)
    c2c = bool(re.search(r"(?i)\b(?:c2c|corp\s*[- ]?to\s*[- ]?corp|corp\s+2\s+corp|contract)\b", text))
    soft = {"fulltime", "full-time", "full time"}
    for term in terms:
        if re.search(r"(?i)(?<!\w)" + re.escape(term) + r"(?!\w)", text):
            if term in soft and c2c:
                continue
            return FilterResult(False, "excluded_keyword")
    if re.search(r"(?i)\bfull[ -]?time\b", text) and not c2c:
        return FilterResult(False, "excluded_keyword")
    hiring_cues = r"\b(?:hiring|looking for|requirement|opening|position|job description|job opportunity|role|contract|immediate need|urgent need|we are seeking|seeking)\b"
    is_job = bool(re.search(hiring_cues, text, re.I))
    if not is_job:
        return FilterResult(False, "not_job")
    if not c2c:
        return FilterResult(False, "not_c2c")
    if not is_usa_job(text): return FilterResult(False, "non_us")
    declared = _declared_title(text)
    candidate = get_candidate(candidate_key)
    post_tags = domain_tags(declared)
    candidate_tags = set(candidate.domains) or set().union(*(domain_tags(item) for item in candidate.search_roles))
    if post_tags and not post_tags.intersection(candidate_tags):
        if post_tags == {"fullstack"} and candidate_tags.intersection({"java", "python", "dotnet", "nodejs", "javascript_frontend", "fullstack"}):
            return FilterResult(True, "ok")
        return FilterResult(False, "mismatched_role")
    if not post_tags:
        logger.debug("Domain unknown for candidate=%s role=%s", candidate_key, role)
    return FilterResult(True, "ok")


def open_scrape_session(headless: bool | None = None):
    """Open an authenticated Playwright session for a bounded read-only scrape."""
    from linkedin_login import require_session
    require_session()
    from playwright.sync_api import sync_playwright
    @contextmanager
    def session():
        """Manage one browser context and page for this scrape operation."""
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=get_settings().headless if headless is None else headless)
            context = browser.new_context(storage_state=str(PATHS.session), viewport={"width": 1366, "height": 900}, locale="en-US")
            try:
                yield context.new_page()
            finally:
                context.close()
                browser.close()
    return session()


def _challenge(page) -> None:
    """Stop immediately if LinkedIn displays an authentication or safety challenge."""
    url = page.url.lower()
    if any(part in url for part in LINKEDIN_SELECTORS["login_url_parts"]):
        raise SessionExpired("LinkedIn session expired; run login setup again.")
    body_text = page.locator("body").inner_text(timeout=2000).lower()
    if any(part in url for part in LINKEDIN_SELECTORS["challenge_url_parts"]) or any(
            phrase in body_text for phrase in LINKEDIN_SELECTORS["challenge_text"]):
        raise ScrapeBlocked("LinkedIn displayed a challenge; scrape stopped.")


def scrape_candidate(page, candidate_key: str, roles: list[str] | None = None) -> ScrapeSummary:
    """Scrape recent search results one role at a time and save safe records incrementally."""
    from bs4 import BeautifulSoup
    from csv_store import insert_recruiter, already_contacted
    candidate = get_candidate(candidate_key)
    selected = roles or list(candidate.search_roles)
    summary = ScrapeSummary()
    seen_posts: set[str] = set()
    for role in selected:
        pending_before = summary.saved_pending
        mismatched_before = summary.saved_mismatched
        query = build_query(role, search_exclusion_terms(candidate_key))
        print(f"\n[Scraper] Searching LinkedIn for: {query}")
        page.goto(build_search_url(query), wait_until="domcontentloaded")
        _challenge(page)
        cards = _result_cards(page)
        try:
            cards.first.wait_for(timeout=8_000)
        except Exception:
            pass
        cards = _result_cards(page)
        # Follow the demonstrated workflow with two page refreshes. Make one
        # extra refresh only when the post cards or author links are still not
        # hydrated after those first two attempts.
        for refresh_attempt in range(1, 4):
            loaded = cards.count() > 0 and _cards_have_authors(cards)
            if refresh_attempt > 2 and loaded:
                break
            logger.info("Refreshing LinkedIn search page (%s/3), role=%s", refresh_attempt, role)
            page.reload(wait_until="domcontentloaded")
            _challenge(page)
            page.wait_for_timeout(2500)
            cards = _result_cards(page)
            try:
                cards.first.wait_for(timeout=5000)
            except Exception:
                pass
            cards = _result_cards(page)
        if cards.count() == 0:
            logger.info("LinkedIn returned no results for role=%s", role)
            summary.per_role[role] = 0
            continue
        count, stale = 0, 0
        for scroll in range(get_settings().scrape_max_scrolls):
            cards = _result_cards(page)
            previous = cards.count()
            if previous >= get_settings().scrape_max_posts_per_role: break
            try:
                more = page.locator(LINKEDIN_SELECTORS["show_more"])
                if more.is_visible(timeout=300):
                    more.click(timeout=1000)
                    page.wait_for_timeout(int(random.uniform(2000, 3500)))
            except Exception:
                pass
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(int(random.uniform(2000, 3500)))
            current = _result_cards(page).count()
            stale = stale + 1 if current <= previous else 0
            if scroll % 5 == 4: _challenge(page)
            if stale >= 3: break
        cards = _result_cards(page)
        cards_to_process = cards.all()[:get_settings().scrape_max_posts_per_role]
        posts_before_role = summary.posts_seen
        print(f"[Scraper] Found {len(cards_to_process)} visible post cards")
        for post_number, card in enumerate(cards_to_process, 1):
            for selector in LINKEDIN_SELECTORS["see_more"]:
                try:
                    controls = card.locator(selector)
                    for control in controls.all():
                        if control.is_visible():
                            control.click(timeout=500)
                            page.wait_for_timeout(int(random.uniform(300, 600)))
                except Exception:
                    pass
            html = card.evaluate("el => el.outerHTML")
            soup = BeautifulSoup(html, "html.parser")
            urn = card.get_attribute("data-urn") or ""
            text = soup.get_text("\n", strip=True)
            links = [a.get("href", "") for a in soup.select(LINKEDIN_SELECTORS["mailto_links"])]
            post_links = [a.get("href", "") for a in soup.select("a[href]")
                          if re.search(r"(?:feed/update/|/posts/|/pulse/|urn:li:activity:)", a.get("href", ""), re.I)]
            url = canonicalize_post_url(urn or " ".join(post_links))
            if not text: continue
            dedup_key = url or hashlib.sha1(text.encode("utf-8", errors="ignore")).hexdigest()
            if dedup_key in seen_posts: continue
            seen_posts.add(dedup_key)
            summary.posts_seen += 1
            authors = soup.select(LINKEDIN_SELECTORS["profile_links"])
            name = extract_recruiter_name(authors[0].get_text(" ", strip=True), authors[0].get("href", "")) if authors else "Hiring Manager"
            profile_url = canonicalize_post_url(urljoin("https://www.linkedin.com", authors[0].get("href", ""))) if authors else ""
            if profile_url and not re.match(r"^https://(?:www\.)?linkedin\.com/in/[^/?#]+/?(?:[?#].*)?$", profile_url, re.I):
                profile_url = ""
            emails = extract_emails(text, links)
            fields = _extract_post_fields(soup, text, role, url, profile_url)
            profile_company = fields["company"]
            result = matches_strict_filter(text, candidate_key, role)
            extracted = {"recruiter_name": name, "recruiter_email": emails[0] if emails else "",
                "role": role, "post_url": url, "job_description": text[:20000], **fields,
                "email_sent_status": ("invalid_post_url" if fields["real_url"] != "true" else
                    "no_email" if not emails else ("eligible" if result.ok else result.reason)),
                "timestamp": ts(), "candidate_key": candidate_key}
            summary.extracted_records.append(extracted)
            print(f"\n[Extractor] Post {post_number}/{len(cards_to_process)}")
            print(f"[Extractor] Name: {name}")
            print(f"[Extractor] Company: {fields['company'] or 'Unknown'}")
            print(f"[Extractor] Job: {fields['job_title'] or 'Unknown'}")
            print(f"[Extractor] Email: {emails[0] if emails else 'Not found'}")
            print(f"[Extractor] Skills: [{fields['skills']}]")
            print(f"[Extractor] US-based: {fields['us_based'].title()}")
            print(f"[Extractor] Profile: {profile_url or 'Not found'}")
            print(f"[Extractor] Real URL: {fields['real_url'].title()}")
            if not url:
                extracted["email_sent_status"] = "invalid_post_url"
                summary.rejected_other += 1
                continue
            if fields["real_url"] != "true":
                summary.rejected_other += 1
                continue
            if not emails:
                summary.no_email += 1
                continue
            if not result.ok and result.reason != "mismatched_role":
                if result.reason == "bench": summary.rejected_bench += 1
                elif result.reason == "non_us": summary.rejected_non_us += 1
                else: summary.rejected_other += 1
                continue
            if already_contacted(candidate_key, emails[0]):
                summary.already_contacted += 1
                extracted["email_sent_status"] = "already_contacted"
                continue
            record = {"recruiter_name": name, "recruiter_email": emails[0], "role": role,
                "post_url": url, "job_description": text[:20000], "email_sent_status": "pending" if result.ok else "mismatched_role",
                "timestamp": ts(), "candidate_key": candidate_key, "company": profile_company,
                "job_title": fields["job_title"], "skills": fields["skills"], "us_based": fields["us_based"],
                "recruiter_profile_url": fields["recruiter_profile_url"], "real_url": fields["real_url"]}
            saved = insert_recruiter(record)
            if not saved:
                summary.duplicates += 1
                extracted["email_sent_status"] = "duplicate"
            else:
                summary.saved_records.append(record)
                if result.ok: summary.saved_pending += 1
                else: summary.saved_mismatched += 1
        print(f"[Scraper] Unique posts after deduplication: {summary.posts_seen - posts_before_role}")
        summary.per_role[role] = summary.saved_pending + summary.saved_mismatched - pending_before - mismatched_before
        time.sleep(random.uniform(5, 10))
    return summary
