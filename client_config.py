"""Operator-editable candidate profiles and resume validation."""
from __future__ import annotations
import re
from dataclasses import dataclass
from pathlib import Path
from config import PATHS, ConfigError
from text_utils import is_valid_email
from utils import slug

GLOBAL_EXCLUSION_KEYWORDS = ["hotlist", "fulltime", "available consultants", "bench"]
LINKEDIN_SEARCH_EXCLUSIONS = ["bench", "sales", "hotlist", "W2", "fulltime"]
CANDIDATE_ROLES = {
    "jane_doe": {
        "primary_role": "React Developer",
        "search_roles": ["React Developer", "Frontend Engineer", "UI Developer"],
        "exclusion_keywords": ["hotlist", "fulltime", "available consultants"],
        "domains": ["javascript_frontend"],
        "allowed_extra_skills": [],
    },
    "aadi_dharaskar": {
        "primary_role": "Java Backend Developer",
        "search_roles": ["Java Backend Developer", "Java Developer", "Backend Developer"],
        "exclusion_keywords": ["hotlist", "fulltime", "available consultants", "bench"],
        "domains": ["java"],
        "allowed_extra_skills": [],
    },
}
CLIENTS = {
    "jane_doe": {
        "name": "Jane Doe", "email": "", "phone": "",
        "linkedin": "", "location": "", "relocation": "",
        "work_auth": "", "availability": "", "experience": "",
        "resume_candidates": ["clients/jane_doe_resume.docx"], "consent_confirmed": False,
    },
    "aadi_dharaskar": {
        "name": "Candidate Two", "email": "", "phone": "",
        "linkedin": "", "location": "", "relocation": "", "work_auth": "",
        "availability": "", "experience": "",
        "resume_candidates": ["clients/Aadi_Resume.pdf"], "consent_confirmed": False,
    },
}

# Keep operator-specific contact details in a local file excluded from Git.
try:
    from client_config_local import CLIENTS as _LOCAL_CLIENTS
except ModuleNotFoundError as exc:
    if exc.name != "client_config_local":
        raise
else:
    CLIENTS.update(_LOCAL_CLIENTS)


@dataclass(frozen=True)
class Candidate:
    """Normalized immutable candidate profile used by application modules."""
    key: str
    name: str
    email: str
    phone: str
    linkedin: str
    location: str
    relocation: str
    work_auth: str
    availability: str
    experience: str
    primary_role: str
    search_roles: tuple[str, ...]
    exclusion_keywords: tuple[str, ...]
    resume_candidates: tuple[Path, ...]
    resume_by_role: dict[str, Path]
    cc_emails: tuple[str, ...]
    domains: frozenset[str]
    allowed_extra_skills: frozenset[str]
    max_rewrite_paragraphs: int
    consent_confirmed: bool


def list_candidates() -> list[str]:
    """Return sorted keys configured in both candidate dictionaries."""
    return sorted(set(CLIENTS) & set(CANDIDATE_ROLES))


def get_candidate(key: str) -> Candidate:
    """Return a typed candidate profile, raising ConfigError for unknown keys."""
    if key not in CLIENTS or key not in CANDIDATE_ROLES:
        raise ConfigError(f"Candidate {key!r} must be present in CLIENTS and CANDIDATE_ROLES.")
    data, roles = CLIENTS[key], CANDIDATE_ROLES[key]
    paths = tuple(_path(p) for p in data.get("resume_candidates", []))
    return Candidate(key, data.get("name", ""), data.get("email", ""), data.get("phone", ""),
        data.get("linkedin", ""), data.get("location", ""), data.get("relocation", ""),
        data.get("work_auth", ""), data.get("availability", ""), data.get("experience", ""),
        roles.get("primary_role", ""), tuple(roles.get("search_roles", [])),
        tuple(roles.get("exclusion_keywords", [])), paths,
        {k.lower(): _path(v) for k, v in roles.get("resume_by_role", {}).items()},
        tuple(data.get("cc_emails", [])), frozenset(roles.get("domains", [])),
        frozenset(roles.get("allowed_extra_skills", [])), int(roles.get("max_rewrite_paragraphs", 40)),
        bool(data.get("consent_confirmed", False)))


def _path(value: str | Path) -> Path:
    """Resolve a configured candidate path relative to the repository root."""
    path = Path(value)
    return path if path.is_absolute() else PATHS.clients.parent / path


def validate_candidate(key: str, *, live: bool, scrape_only: bool = False) -> list[str]:
    """Return profile issues, allowing role-only profiles for discovery-only runs."""
    problems: list[str] = []
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", key) or key not in CLIENTS or key not in CANDIDATE_ROLES:
        return [f"Candidate key {key!r} must exist in CLIENTS and CANDIDATE_ROLES and match the required format."]
    candidate = get_candidate(key)
    roles = [r.strip().lower() for r in candidate.search_roles]
    if not candidate.primary_role.strip():
        problems.append(f"{key}: primary_role is required.")
    if any(not role for role in roles):
        problems.append(f"{key}: search_roles contains a blank entry.")
    if not roles:
        problems.append(f"{key}: at least one search role is required.")
    if len(roles) != len(set(roles)):
        problems.append(f"{key}: search_roles contains case-insensitive duplicates.")
    if scrape_only:
        return problems
    required = ("name", "email", "phone", "linkedin", "location", "relocation", "work_auth", "availability", "experience", "primary_role")
    for field in required:
        value = CLIENTS[key].get(field) if field != "primary_role" else CANDIDATE_ROLES[key].get(field)
        if not isinstance(value, str) or not value.strip():
            problems.append(f"{key}: {field} is required.")
    if not is_valid_email(candidate.email, allow_configured=True):
        problems.append(f"{key}: email is invalid or is a placeholder.")
    for email in candidate.cc_emails:
        if not is_valid_email(email, allow_configured=True):
            problems.append(f"{key}: CC email {email!r} is invalid.")
    if not candidate.resume_candidates:
        problems.append(f"{key}: at least one resume path is required.")
    for path in candidate.resume_candidates:
        if not path.is_file() or path.stat().st_size == 0 or path.stat().st_size > 10 * 1024 * 1024 or path.suffix.lower() not in {".docx", ".pdf"}:
            problems.append(f"{key}: resume {path} must exist, be non-empty, .docx or .pdf, and at most 10 MB.")
            continue
        try:
            if path.suffix.lower() == ".docx":
                from docx import Document
                Document(path)
            else:
                from pypdf import PdfReader
                if not any(page.extract_text() for page in PdfReader(str(path)).pages):
                    problems.append(f"{key}: scanned PDF not supported ({path}).")
        except Exception:
            problems.append(f"{key}: resume could not be opened ({path}).")
    if live:
        if not candidate.consent_confirmed:
            problems.append(f"{key}: candidate consent_confirmed must be True for Live mode.")
        if candidate.email.lower().endswith(("@example.com", "@example.org")):
            problems.append(f"{key}: placeholder email is not allowed in Live mode.")
        digits = re.sub(r"\D", "", candidate.phone)
        if len(digits) < 7 or len(set(digits)) == 1:
            problems.append(f"{key}: phone must contain at least seven non-placeholder digits for Live mode.")
    return problems


def resolve_resume(key: str, role: str) -> Path:
    """Resolve the best configured resume for a role or raise ResumeError."""
    from resume_customizer import ResumeError
    candidate = get_candidate(key)
    if role.lower() in candidate.resume_by_role:
        return candidate.resume_by_role[role.lower()]
    role_slug = slug(role).replace("-", " ")
    words = role_slug.split()
    for path in candidate.resume_candidates:
        stem = path.stem.lower().replace("_", " ").replace("-", " ")
        if role_slug in stem or all(word in stem for word in words):
            return path
    for path in candidate.resume_candidates:
        if path.exists():
            return path
    raise ResumeError(f"Candidate {key} has no available resume; checked: {', '.join(map(str, candidate.resume_candidates))}.")


def exclusion_terms(key: str) -> list[str]:
    """Return unique lower-case global and candidate-specific exclusions."""
    candidate = get_candidate(key)
    return list(dict.fromkeys(word.lower() for word in (*GLOBAL_EXCLUSION_KEYWORDS, *candidate.exclusion_keywords)))


def search_exclusion_terms(key: str) -> list[str]:
    """Return search-only terms from the demonstrated LinkedIn query pattern."""
    candidate = get_candidate(key)
    return list(dict.fromkeys(word for word in (*LINKEDIN_SEARCH_EXCLUSIONS, *candidate.exclusion_keywords)))
