"""Persist and apply the system policy for automatic spelling checks."""

import unicodedata

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import Boolean, CheckConstraint, Integer, String
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from qnu.domains.ocr.review.text import leaf_units
from qnu.platform.database import Base

MAX_GLOSSARY_TERMS = 300
MAX_GLOSSARY_TERM_LENGTH = 120
MAX_SPELLING_PROVIDERS = 8
MAX_VISUAL_PROVIDERS = 8

SUGGESTED_QNU_GLOSSARY: tuple[str, ...] = (
    "ĐHQN",
    "QNU",
    "Trường Đại học Quy Nhơn",
    "Hội đồng trường",
    "Ban Giám hiệu",
    "HCTH",
    "VT",
    "TC-KT",
    "ĐTĐH",
    "SĐH",
    "ĐBCL",
    "KTNB",
    "KHCN",
    "CTSV",
    "AUN-QA",
    "SAR",
    "Hiệu trưởng",
    "Phó Hiệu trưởng",
    "Trưởng phòng",
    "Trưởng khoa",
    "Trưởng đơn vị",
    "Viện trưởng",
    "Tổ trưởng",
    "Bộ Giáo dục và Đào tạo",
    "BGDĐT",
    "GDĐT",
    "QĐ-ĐHQN",
    "NQ-HĐT",
    "TT-BGDĐT",
    "TT-BTC",
    "NĐ-CP",
    "UBND",
    "Ban Thường vụ Đảng ủy",
    "Hội đồng Khoa học và Đào tạo",
    "Hội đồng Thi đua - Khen thưởng",
    "Phòng Đào tạo",
    "Phòng Tổ chức - Nhân sự",
    "Phòng Kế hoạch - Tài chính",
    "Phòng Hành chính - Tổng hợp",
    "Phòng Khảo thí và Bảo đảm chất lượng",
    "Phòng Tuyển sinh và Công tác sinh viên",
    "Phòng KHCN & HTQT",
    "Trung tâm Số và Học liệu",
    "KHTC",
    "TCNS",
    "KTCL",
    "HTQT",
    "CSĐT",
    "CSGD",
    "CTĐT",
    "HĐTS",
    "HĐBT",
    "HĐDV",
    "HĐLĐ",
    "ĐGNL",
    "THPT",
    "TDTT",
    "NCKH",
    "VBCC",
    "PGS",
    "ThS",
    "NGND",
    "NGƯT",
    "IUC",
    "ACCA",
)


def normalize_glossary_terms(terms: list[str] | tuple[str, ...] | None) -> list[str]:
    if not terms:
        return []
    if any(not isinstance(term, str) for term in terms):
        raise ValueError("Danh sách thuật ngữ chỉ nhận chuỗi văn bản.")
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in terms:
        term = unicodedata.normalize("NFC", " ".join(raw.split()))
        if not term or len(term) > MAX_GLOSSARY_TERM_LENGTH:
            continue
        key = term.casefold()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(term)
        if len(cleaned) >= MAX_GLOSSARY_TERMS:
            break
    return cleaned


class SpellingDefaults(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", from_attributes=True)
    ocr: bool = True
    pdf_text: bool = False
    word_text: bool = False
    total_passes: int = Field(2, ge=1, le=4)
    domain_glossary: list[str] = Field(default_factory=list, max_length=MAX_GLOSSARY_TERMS)
    spelling_provider_ids: list[str] = Field(
        default_factory=list, max_length=MAX_SPELLING_PROVIDERS
    )
    visual_verification_enabled: bool = True
    visual_provider_id: str | None = Field(default=None, max_length=64)
    visual_provider_ids: list[str] = Field(default_factory=list, max_length=MAX_VISUAL_PROVIDERS)

    @field_validator("domain_glossary", mode="before")
    @classmethod
    def _clean_glossary(cls, value: object) -> object:
        if value is None:
            return []
        if isinstance(value, (list, tuple)):
            return normalize_glossary_terms(list(value))
        return value

    @field_validator("spelling_provider_ids", mode="before")
    @classmethod
    def _clean_spelling_providers(cls, value: object) -> object:
        if value is None:
            return []
        if isinstance(value, (list, tuple)):
            cleaned: list[str] = []
            seen: set[str] = set()
            for raw in value:
                if not isinstance(raw, str):
                    cleaned.append(raw)
                    continue
                item = raw.strip()
                if not item or item in seen or len(item) > 64:
                    continue
                seen.add(item)
                cleaned.append(item)
                if len(cleaned) >= MAX_SPELLING_PROVIDERS:
                    break
            return cleaned
        return value

    @field_validator("visual_provider_id", mode="before")
    @classmethod
    def _clean_visual_provider(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("visual_provider_ids", mode="before")
    @classmethod
    def _clean_visual_providers(cls, value: object) -> object:
        if value is None:
            return []
        if isinstance(value, (list, tuple)):
            cleaned: list[str] = []
            seen: set[str] = set()
            for raw in value:
                if not isinstance(raw, str):
                    cleaned.append(raw)
                    continue
                item = raw.strip()
                if not item or item in seen or len(item) > 64:
                    continue
                seen.add(item)
                cleaned.append(item)
                if len(cleaned) >= MAX_VISUAL_PROVIDERS:
                    break
            return cleaned
        return value

    @model_validator(mode="after")
    def _sync_visual_providers(self) -> "SpellingDefaults":
        if "visual_provider_ids" in self.model_fields_set:
            self.visual_provider_id = (
                self.visual_provider_ids[0] if self.visual_provider_ids else None
            )
        elif "visual_provider_id" in self.model_fields_set:
            self.visual_provider_ids = (
                [self.visual_provider_id] if self.visual_provider_id else []
            )
        elif self.visual_provider_id and not self.visual_provider_ids:
            self.visual_provider_ids = [self.visual_provider_id]
        elif self.visual_provider_ids and not self.visual_provider_id:
            self.visual_provider_id = self.visual_provider_ids[0]
        return self


class SpellingDefaultsRow(Base):
    __tablename__ = "ocr_spelling_defaults"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_ocr_spelling_defaults_singleton"),
        CheckConstraint("total_passes >= 1 AND total_passes <= 4", name="ck_ocr_spelling_defaults_passes"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    ocr: Mapped[bool] = mapped_column(Boolean)
    pdf_text: Mapped[bool] = mapped_column(Boolean)
    word_text: Mapped[bool] = mapped_column(Boolean)
    total_passes: Mapped[int] = mapped_column(Integer, nullable=False, default=2, server_default="2")
    domain_glossary: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=sa.text("'[]'::jsonb"),
    )
    spelling_provider_ids: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=sa.text("'[]'::jsonb"),
    )
    visual_verification_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sa.text("true")
    )
    visual_provider_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, default=None
    )
    visual_provider_ids: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=sa.text("'[]'::jsonb"),
    )


async def read(db: AsyncSession) -> SpellingDefaults:
    row = await db.get(SpellingDefaultsRow, 1)
    return SpellingDefaults.model_validate(row) if row else SpellingDefaults()


async def save(db: AsyncSession, policy: SpellingDefaults) -> SpellingDefaults:
    values = policy.model_dump()
    statement = insert(SpellingDefaultsRow).values(id=1, **values)
    specified = policy.model_dump(exclude_unset=True)
    if "visual_provider_ids" in specified or "visual_provider_id" in specified:
        specified["visual_provider_ids"] = policy.visual_provider_ids
        specified["visual_provider_id"] = policy.visual_provider_id
    statement = (
        statement.on_conflict_do_update(index_elements=["id"], set_=specified)
        if specified
        else statement.on_conflict_do_nothing(index_elements=["id"])
    )
    await db.execute(statement)
    await db.commit()
    return await read(db)


def eligible_ids(document: dict, extension: str, policy: SpellingDefaults) -> set[str]:
    native_enabled = {".pdf": policy.pdf_text, ".docx": policy.word_text}.get(extension, False)
    pages = [
        {
            **page,
            "blocks": [
                block
                for block in page["blocks"]
                if (native_enabled if block.get("origin") == "native" else policy.ocr)
            ],
        }
        for page in document["pages"]
    ]
    return {unit.evidence_id for unit, _ in leaf_units({"pages": pages})}
