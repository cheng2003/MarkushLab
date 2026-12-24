"""Shared feedback details fixtures and assertions."""
from io import BytesIO
from docx import Document


def document(response):
    assert response.status_code == 200, response.content[:120]
    doc = Document(BytesIO(response.content))
    return "\n".join(p.text for p in doc.paragraphs), doc.tables
