"""Policy and FAQ documents: parsing, metadata and consistent chunking.

Documents are Markdown files with a small front-matter block:

    ---
    doc_id: shipping-policy
    title: Shipping Policy
    category: shipping
    source_url: /demo#policy-shipping
    last_updated: 2026-09-01
    ---

Chunks follow ``##`` section boundaries so every retrieved passage carries a
meaningful section name, and long sections are split on line boundaries with
a fixed overlap. Chunk IDs are content hashes, so re-ingesting the same
document never creates duplicates.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

ALLOWED_DOC_SUFFIXES = (".md", ".txt", ".pdf", ".docx")
_DOC_ID_RE = re.compile(r"[^a-z0-9]+")


@dataclass
class Document:
    doc_id: str
    title: str
    body: str
    category: str = "general"
    source_url: str | None = None
    last_updated: str | None = None
    path: str | None = None

    def metadata(self) -> dict:
        return {
            "doc_id": self.doc_id,
            "title": self.title,
            "category": self.category,
            "source_url": self.source_url or "",
            "last_updated": self.last_updated or "",
        }


@dataclass
class Chunk:
    id: str
    text: str
    metadata: dict = field(default_factory=dict)


def slugify(value: str) -> str:
    return _DOC_ID_RE.sub("-", value.lower()).strip("-")[:64] or "document"


def parse_document(text: str, fallback_id: str, path: str | None = None) -> Document:
    meta: dict[str, str] = {}
    body = text.lstrip("﻿")
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n", body, re.DOTALL)
    if match:
        for line in match.group(1).splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                meta[key.strip().lower()] = value.strip()
        body = body[match.end():]

    title = meta.get("title")
    if not title:
        heading = re.search(r"^#\s+(.+)$", body, re.MULTILINE)
        title = heading.group(1).strip() if heading else fallback_id.replace("-", " ").title()
    return Document(
        doc_id=slugify(meta.get("doc_id") or fallback_id),
        title=title,
        body=body.strip(),
        category=meta.get("category", "general").lower(),
        source_url=meta.get("source_url") or None,
        last_updated=meta.get("last_updated") or None,
        path=path,
    )


def extract_text(filename: str, data: bytes) -> str:
    """Turn an uploaded policy file into text. PDF/DOCX support needs optional libraries."""
    suffix = Path(filename).suffix.lower()
    if suffix in (".md", ".txt"):
        return data.decode("utf-8", errors="replace")
    if suffix == ".pdf":
        try:
            import fitz  # PyMuPDF
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise ValueError("PDF support requires the 'pymupdf' package") from exc
        with fitz.open(stream=data, filetype="pdf") as pdf:
            return "\n\n".join(page.get_text() for page in pdf)
    if suffix == ".docx":
        try:
            import docx2txt
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise ValueError("DOCX support requires the 'docx2txt' package") from exc
        import io

        return docx2txt.process(io.BytesIO(data))
    raise ValueError(f"Unsupported document type {suffix!r}; use one of {', '.join(ALLOWED_DOC_SUFFIXES)}")


def load_documents(directory: Path) -> list[Document]:
    documents: list[Document] = []
    if not directory.exists():
        return documents
    for path in sorted(directory.iterdir()):
        if path.suffix.lower() in (".md", ".txt") and path.is_file():
            documents.append(parse_document(path.read_text(encoding="utf-8"), path.stem, str(path)))
    return documents


def chunk_document(document: Document, chunk_size: int = 700, overlap: int = 80) -> list[Chunk]:
    sections = _split_sections(document.body)
    chunks: list[Chunk] = []
    for section_title, section_text in sections:
        for index, piece in enumerate(_split_text(section_text, chunk_size, overlap)):
            heading = f"{document.title} — {section_title}" if section_title else document.title
            text = f"{heading}\n{piece}"
            digest = hashlib.sha1(f"{document.doc_id}|{section_title}|{piece}".encode()).hexdigest()[:16]
            metadata = document.metadata() | {"section": section_title or "", "chunk_index": index}
            chunks.append(Chunk(id=f"{document.doc_id}-{digest}", text=text, metadata=metadata))
    return chunks


def chunk_documents(documents: list[Document], chunk_size: int = 700, overlap: int = 80) -> list[Chunk]:
    unique: dict[str, Chunk] = {}
    for document in documents:
        for chunk in chunk_document(document, chunk_size, overlap):
            unique.setdefault(chunk.id, chunk)  # identical content is stored once
    return list(unique.values())


def _split_sections(body: str) -> list[tuple[str, str]]:
    sections: list[tuple[str, str]] = []
    current_title, lines = "", []
    for line in body.splitlines():
        if line.startswith("## "):
            if _meaningful(lines):
                sections.append((current_title, _clean_lines(lines)))
            current_title, lines = line[3:].strip(), []
        elif line.startswith("# ") or line.startswith("> "):
            continue  # document title and demo notices are not content
        else:
            lines.append(line)
    if _meaningful(lines):
        sections.append((current_title, _clean_lines(lines)))
    return sections


def _meaningful(lines: list[str]) -> bool:
    return any(line.strip() for line in lines)


def _clean_lines(lines: list[str]) -> str:
    return "\n".join(line.rstrip() for line in lines).strip()


def _split_text(text: str, chunk_size: int, overlap: int) -> list[str]:
    if len(text) <= chunk_size:
        return [text]
    lines = [line for line in text.splitlines() if line.strip()]
    pieces: list[str] = []
    current = ""
    for line in lines:
        while len(line) > chunk_size:  # a single very long line
            pieces.append((current + "\n" + line[:chunk_size]).strip() if current else line[:chunk_size])
            current = ""
            line = line[chunk_size - overlap:]
        candidate = f"{current}\n{line}".strip() if current else line
        if len(candidate) > chunk_size and current:
            pieces.append(current)
            tail = current[-overlap:] if overlap else ""
            current = f"{tail}\n{line}".strip() if tail else line
        else:
            current = candidate
    if current:
        pieces.append(current)
    return pieces
