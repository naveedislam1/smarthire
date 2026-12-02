"""Uploaded documents: validation, text extraction, and skill extraction.

Used by the candidates service (resumes) and the jobs service (job description
files). Deterministic and local — no external parsing service, no GenAI.
Supported: PDF, DOCX and plain text.
"""

from __future__ import annotations

import io
import re

from smarthire_common.exceptions import ValidationError

MAX_DOCUMENT_BYTES = 5 * 1024 * 1024  # 5 MB

_EXTENSIONS = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".txt": "txt",
    ".md": "txt",
}
_CONTENT_TYPES = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "text/plain": "txt",
    "text/markdown": "txt",
}

KNOWN_SKILLS: tuple[str, ...] = (
    "python", "fastapi", "django", "flask", "sql", "postgresql", "mysql", "mongodb",
    "redis", "kafka", "rabbitmq", "celery", "temporal", "docker", "kubernetes",
    "aws", "gcp", "azure", "react", "typescript", "javascript", "node.js", "go",
    "rust", "java", "kotlin", "c#", "c++", "graphql", "rest", "grpc", "terraform",
    "linux", "git", "ci/cd", "pandas", "numpy", "machine learning", "pytorch",
    "tensorflow", "spark", "airflow", "elasticsearch", "html", "css",
)


def document_kind(filename: str | None, content_type: str | None) -> str:
    """Return ``pdf`` | ``docx`` | ``txt`` or raise ValidationError."""
    name = (filename or "").lower()
    for ext, kind in _EXTENSIONS.items():
        if name.endswith(ext):
            return kind
    kind = _CONTENT_TYPES.get((content_type or "").split(";")[0].strip().lower())
    if kind is None:
        raise ValidationError("Unsupported file type. Upload a PDF, DOCX or TXT file.")
    return kind


def validate_size(data: bytes) -> None:
    if not data:
        raise ValidationError("The uploaded file is empty.")
    if len(data) > MAX_DOCUMENT_BYTES:
        raise ValidationError(
            f"The uploaded file is too large (max {MAX_DOCUMENT_BYTES // (1024 * 1024)} MB)."
        )


def extract_text(data: bytes, kind: str) -> str:
    """Extract plain text from a document. Raises ValidationError if unreadable."""
    try:
        if kind == "pdf":
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(data))
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
        elif kind == "docx":
            from docx import Document

            doc = Document(io.BytesIO(data))
            text = "\n".join(p.text for p in doc.paragraphs)
        else:
            text = data.decode("utf-8", errors="replace")
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError(f"Could not read the uploaded {kind.upper()} file.") from exc
    text = re.sub(r"[ \t]+", " ", text).strip()
    if not text:
        raise ValidationError(
            "No text could be extracted from the file (is it a scanned image?)."
        )
    return text


def extract_skills(text: str, vocabulary: tuple[str, ...] = KNOWN_SKILLS) -> list[str]:
    """Known skills mentioned in ``text``, in vocabulary order."""
    lowered = text.lower()
    return [
        skill
        for skill in vocabulary
        if re.search(rf"(?<![a-z0-9]){re.escape(skill)}(?![a-z0-9+#])", lowered)
    ]


_YEARS_RE = re.compile(r"(\d{1,2})\+?\s*(?:years?|yrs?)\b", re.IGNORECASE)


def extract_experience_years(text: str) -> int | None:
    """The largest "N years" figure in the text — a rough experience estimate."""
    years = [int(m) for m in _YEARS_RE.findall(text) if 0 < int(m) <= 50]
    return max(years) if years else None
