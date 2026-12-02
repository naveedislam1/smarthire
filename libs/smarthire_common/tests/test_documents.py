"""Document parsing: type detection, text extraction, skills/experience."""

import io

import pytest
from smarthire_common.documents import (
    document_kind,
    extract_experience_years,
    extract_skills,
    extract_text,
    validate_size,
)
from smarthire_common.exceptions import ValidationError


def test_document_kind_by_extension_and_content_type() -> None:
    assert document_kind("cv.PDF", None) == "pdf"
    assert document_kind("cv.docx", None) == "docx"
    assert document_kind("blob", "text/plain") == "txt"
    with pytest.raises(ValidationError):
        document_kind("cv.exe", "application/octet-stream")


def test_validate_size() -> None:
    with pytest.raises(ValidationError):
        validate_size(b"")
    with pytest.raises(ValidationError):
        validate_size(b"x" * (5 * 1024 * 1024 + 1))


def test_extract_text_docx() -> None:
    from docx import Document

    doc = Document()
    doc.add_paragraph("Senior engineer, 6 years of Python and Kafka.")
    buf = io.BytesIO()
    doc.save(buf)
    text = extract_text(buf.getvalue(), "docx")
    assert "Python and Kafka" in text


def test_extract_text_rejects_garbage_pdf() -> None:
    with pytest.raises(ValidationError):
        extract_text(b"%PDF-not really", "pdf")


def test_extract_skills_and_years() -> None:
    text = "Built Node.js and Go services on AWS; 7+ years experience, CI/CD owner."
    skills = extract_skills(text)
    assert {"node.js", "go", "aws", "ci/cd"} <= set(skills)
    assert "java" not in skills  # no false match inside "javascript"-like words
    assert extract_experience_years(text) == 7
    assert extract_experience_years("no figures here") is None
