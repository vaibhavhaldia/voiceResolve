"""Immutable policy releases, citation identities and deterministic section chunking."""

from dataclasses import dataclass
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")]
Locale = Literal["en", "hi", "hinglish"]


class PolicyModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Reference(PolicyModel):
    document_id: Slug
    section_id: Slug


class Section(PolicyModel):
    section_id: Slug
    heading: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    references: tuple[Reference, ...] = Field(default=(), max_length=4)


class PolicyDocument(PolicyModel):
    document_id: Slug
    version: Annotated[int, Field(strict=True, ge=1, le=10000)]
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    source: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    locale: Locale
    category: Slug
    audience: Literal["customer", "staff"]
    effective_from: date
    effective_until: date | None = None
    sections: tuple[Section, ...] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def check_document(self):
        if self.effective_until and self.effective_until <= self.effective_from:
            raise ValueError("Policy effective interval must be nonempty")
        if len({section.section_id for section in self.sections}) != len(self.sections):
            raise ValueError("Duplicate section ID")
        return self

    def content_hash(self) -> str:
        encoded = json.dumps(self.model_dump(mode="json"), ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode("utf-8")
        return sha256(encoded).hexdigest()


class PolicyManifest(PolicyModel):
    tenant_id: Slug
    documents: tuple[PolicyDocument, ...] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def unique_versions(self):
        keys = [(doc.document_id, doc.version) for doc in self.documents]
        if len(set(keys)) != len(keys):
            raise ValueError("Duplicate document version")
        return self

    @classmethod
    def load(cls, path: Path):
        if path.stat().st_size > 2_000_000:
            raise ValueError("Policy manifest exceeds maximum size")
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("Duplicate policy manifest key")
                result[key] = value
            return result

        try:
            return cls.model_validate(json.loads(path.read_text(encoding="utf-8"),
                                                 object_pairs_hook=unique_object))
        except ValidationError:
            raise ValueError("Invalid policy manifest schema") from None


@dataclass(frozen=True)
class Chunk:
    section_id: str
    chunk_index: int
    heading: str
    content: str
    start_offset: int
    end_offset: int
    references: tuple[Reference, ...]


def chunks(document: PolicyDocument, size: int = 700, overlap: int = 100) -> list[Chunk]:
    """Overlapping exact source spans, preferring whitespace boundaries."""
    if size <= 0 or not 0 <= overlap < size:
        raise ValueError("Invalid chunk bounds")
    result = []
    for section in document.sections:
        start, index = 0, 1
        while start < len(section.text):
            end = min(start + size, len(section.text))
            if end < len(section.text):
                boundary = section.text.rfind(" ", start + size // 2, end)
                if boundary > start:
                    end = boundary
            result.append(Chunk(section.section_id, index, section.heading, section.text[start:end],
                                start, end, section.references))
            if end == len(section.text):
                break
            start = max(start + 1, end - overlap)
            index += 1
    return result


def citation_id(document_id: str, version: int, section_id: str, chunk_index: int) -> str:
    return f"{document_id}@{version}#{section_id}:{chunk_index}"
