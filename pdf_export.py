"""Safe subprocess-based resume PDF conversion and hash-keyed base caches."""
from __future__ import annotations
import hashlib
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from config import PATHS, get_settings
from errors import ResumeError
from lock_util import file_lock

logger = logging.getLogger(__name__)


def cleanup_scratch() -> None:
    """Remove ordinary scratch files older than 14 days and base cache entries older than 90 days."""
    root = PATHS.scratch
    if not root.exists(): return
    cutoff = datetime.now().timestamp() - timedelta(days=14).total_seconds()
    base_cutoff = datetime.now().timestamp() - timedelta(days=90).total_seconds()
    for item in root.rglob("*"):
        if not item.is_file(): continue
        is_base = root / "base" in item.parents
        if item.stat().st_mtime < (base_cutoff if is_base else cutoff):
            try: item.unlink()
            except OSError as exc: logger.warning("Could not clean stale scratch file %s: %s", item.name, type(exc).__name__)


def validate_pdf(pdf_path: Path) -> None:
    """Validate a generated PDF's size, page count, readability, and text layer."""
    try:
        if not pdf_path.is_file() or not 1024 <= pdf_path.stat().st_size <= 10 * 1024 * 1024:
            raise ResumeError(f"Invalid PDF size: {pdf_path}")
        from pypdf import PdfReader
        reader = PdfReader(str(pdf_path))
        if not reader.pages or not (reader.pages[0].extract_text() or "").strip():
            raise ResumeError(f"PDF has no readable text: {pdf_path}")
    except ResumeError:
        raise
    except Exception as exc:
        raise ResumeError(f"Could not validate PDF {pdf_path}: {exc}") from exc


def pdf_page_count(pdf_path: Path) -> int:
    """Return the page count for a readable PDF."""
    try:
        from pypdf import PdfReader
        return len(PdfReader(str(pdf_path)).pages)
    except Exception as exc:
        raise ResumeError(f"Could not read PDF {pdf_path}: {exc}") from exc


def _ascii_copy(source: Path, suffix: str) -> Path:
    """Create an ASCII-safe scratch copy for external conversion programs."""
    directory = PATHS.scratch / "convert"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"input_{hashlib.sha256(str(source.resolve()).encode()).hexdigest()[:12]}{suffix}"
    shutil.copy2(source, target)
    return target


def docx_to_pdf(docx_path: Path, pdf_path: Path, *, timeout: int = 120) -> Path:
    """Convert DOCX to a validated PDF using Word or the configured LibreOffice engine."""
    source = _ascii_copy(Path(docx_path), ".docx")
    target = Path(pdf_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    PATHS.scratch.mkdir(parents=True, exist_ok=True)
    if target.exists(): target.unlink()
    s = get_settings()
    with file_lock("word"):
        for attempt in range(2):
            try:
                if target.exists(): target.unlink()
                if s.pdf_engine == "word":
                    subprocess.run([sys.executable, "-m", "docx2pdf", str(source), str(target)],
                                   check=True, timeout=timeout, capture_output=True)
                else:
                    result = subprocess.run([s.libreoffice_path, "--headless", "--convert-to", "pdf",
                                             "--outdir", str(target.parent), str(source)],
                                            check=True, timeout=timeout, capture_output=True)
                    produced = target.parent / (source.stem + ".pdf")
                    if produced != target and produced.exists(): produced.replace(target)
                validate_pdf(target)
                return target
            except subprocess.TimeoutExpired as exc:
                logger.warning("PDF conversion timed out; a stray WINWORD.EXE may remain")
                if attempt:
                    raise ResumeError("PDF conversion timed out") from exc
            except (subprocess.SubprocessError, OSError) as exc:
                if attempt:
                    raise ResumeError(f"PDF conversion failed: {type(exc).__name__}") from exc
    raise ResumeError("PDF conversion failed")


def pdf_to_docx(pdf_path: Path, docx_path: Path) -> Path:
    """Convert a text-based PDF resume to DOCX with pdf2docx."""
    try:
        from pypdf import PdfReader
        if not any(page.extract_text() for page in PdfReader(str(pdf_path)).pages):
            raise ResumeError("scanned PDF not supported")
        from pdf2docx import Converter
        docx_path.parent.mkdir(parents=True, exist_ok=True)
        converter = Converter(str(pdf_path))
        try:
            converter.convert(str(docx_path))
        finally:
            converter.close()
        return docx_path
    except ResumeError:
        raise
    except Exception as exc:
        raise ResumeError(f"PDF-to-DOCX conversion failed: {type(exc).__name__}") from exc


def _cache_key(source: Path) -> str:
    """Calculate the stable cache key for a source file version."""
    stat = source.stat()
    raw = f"{source.resolve()}:{stat.st_size}:{stat.st_mtime_ns}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def base_resume_docx(source: Path) -> Path:
    """Return a DOCX source, converting and caching PDF inputs."""
    source = Path(source)
    if source.suffix.lower() == ".docx": return source
    folder = PATHS.scratch / "base"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{_cache_key(source)}.docx"
    if not target.exists():
        logger.warning("DOCX source recommended for best resume layout preservation")
        pdf_to_docx(source, target)
    return target


def base_resume_pdf(source: Path) -> Path:
    """Return a hash-keyed cached PDF for a DOCX or PDF base resume."""
    source = Path(source)
    folder = PATHS.scratch / "base"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{_cache_key(source)}.pdf"
    if not target.exists():
        docx_to_pdf(base_resume_docx(source), target)
    return target
