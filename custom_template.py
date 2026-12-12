"""Skeleton for a client-specific resume layout unsupported by the default parser."""
from __future__ import annotations
from errors import ResumeError


def extract_custom_sections(document, candidate):
    """Implement custom section detection for the candidate's document structure."""
    raise NotImplementedError("Implement candidate-specific extraction and reuse validate_rewrite")


def write_custom_sections(document, sections, rewrite, accepted):
    """Implement style-preserving writes for candidate-specific resume sections."""
    raise NotImplementedError("Implement candidate-specific writes and reuse apply_rewrite guarantees")


def customize(candidate_key: str, role: str, job_description: str):
    """Placeholder customizer contract; install a client-specific implementation."""
    raise ResumeError("No custom resume template is configured for this candidate")
