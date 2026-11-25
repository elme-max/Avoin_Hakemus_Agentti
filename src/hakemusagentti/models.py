"""Database models: one class per table (SQLAlchemy 2.x typed ORM style).

Design choices:

- Only portable column types, so the same models work on SQLite now and on
  PostgreSQL (e.g. Supabase) later just by changing DATABASE_URL.
- Status columns are Python StrEnums stored as plain text, not as a native
  database ENUM type. Adding a new status later needs no schema change.
- All timestamps are timezone-aware and stored in UTC (see UTCDateTime).
- JSON columns: assign a new dict instead of changing the old one in place.
  SQLAlchemy does not notice in-place changes inside a dict.
"""

from __future__ import annotations

import enum
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Enum, ForeignKey, Text
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator


def utcnow() -> datetime:
    """Current time as a timezone-aware UTC datetime."""
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """Datetime column that only accepts and returns timezone-aware UTC values.

    SQLite has no real datetime type and drops the timezone when saving.
    Without this type, values would come back "naive", and comparing them
    with aware datetimes (e.g. from the Microsoft Graph API) raises TypeError.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("Naive datetime: use a timezone-aware one, e.g. utcnow()")
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is not None and value.tzinfo is None:
            # SQLite returns naive values. We know they were stored in UTC.
            value = value.replace(tzinfo=UTC)
        return value


# --- Allowed values for status-like columns -----------------------------------


class CompanyStatus(enum.StrEnum):
    NEW = "new"  # found in YTJ, nothing else done yet
    CHANNEL_FOUND = "channel_found"  # official application channel found
    NO_CHANNEL = "no_channel"  # no channel found: listed for you to decide
    RESEARCHED = "researched"  # researched and fits the profile
    SKIPPED = "skipped"  # e.g. "no open applications" or poor fit, see skip_reason
    APPLIED = "applied"  # an application has been sent


class ChannelType(enum.StrEnum):
    """Official application channel, in order of preference."""

    ATS_FORM = "ats_form"  # open application form (own site or ATS, e.g. Teamtailor)
    EMAIL = "email"  # application email address published by the company itself
    CONTACT_PERSON = "contact_person"  # recruiter/HR person named on the company site
    NONE = "none"  # none of the above


class Language(enum.StrEnum):
    FI = "fi"
    EN = "en"


class ApplicationStatus(enum.StrEnum):
    DRAFT = "draft"  # being written
    AWAITING_APPROVAL = "awaiting_approval"  # in Google Docs, waiting for your decision
    APPROVED = "approved"
    DISCARDED = "discarded"  # you rejected it in review (an addition to the spec)
    OUTLOOK_DRAFT = "outlook_draft"  # Outlook draft created, you send it yourself
    FORM_READY = "form_ready"  # form package ready, you fill in the form yourself
    SENT = "sent"
    REPLIED = "replied"


class ResponseCategory(enum.StrEnum):
    INTERESTED = "interested"
    INTERVIEW = "interview"
    REJECTION = "rejection"
    AUTO_REPLY = "auto_reply"
    OTHER = "other"


# --- Tables ---------------------------------------------------------------------


class Base(DeclarativeBase):
    """Base class of all models.

    type_annotation_map decides which column type each Python type hint becomes,
    e.g. Mapped[datetime] -> UTCDateTime. `X | None` makes the column nullable.
    """

    type_annotation_map = {
        datetime: UTCDateTime(),
        dict[str, Any]: JSON(),
        # Every enum column: VARCHAR(32) holding the value ("new"), not the name ("NEW").
        enum.Enum: Enum(
            enum.Enum,
            native_enum=False,
            length=32,
            validate_strings=True,  # a typo like "nwe" raises an error instead of being saved
            values_callable=lambda enum_class: [member.value for member in enum_class],
        ),
    }


class Company(Base):
    """A company found in YTJ open data, and what we learn about it later."""

    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[str] = mapped_column(unique=True)  # Y-tunnus, e.g. "1234567-8"
    name: Mapped[str]
    industry_code: Mapped[str | None]  # TOL code
    municipality: Mapped[str | None]  # kotikunta
    company_form: Mapped[str | None]  # yhtiömuoto, e.g. OY / OYJ
    registration_date: Mapped[date | None]
    website: Mapped[str | None]
    size_estimate: Mapped[str | None]
    status: Mapped[CompanyStatus] = mapped_column(default=CompanyStatus.NEW, index=True)
    skip_reason: Mapped[str | None] = mapped_column(Text)

    # Official application channel (stage 2). The evidence tells where the
    # channel was seen, so that you can check it yourself.
    channel_type: Mapped[ChannelType | None]
    channel_url_or_address: Mapped[str | None]
    channel_evidence_url: Mapped[str | None]
    channel_evidence_quote: Mapped[str | None] = mapped_column(Text)
    channel_checked_at: Mapped[datetime | None]

    # Research results (stage 3): summary, hooks for the letter, suitable roles.
    research: Mapped[dict[str, Any] | None]
    researched_at: Mapped[datetime | None]

    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)

    contacts: Mapped[list[Contact]] = relationship(
        back_populates="company", cascade="all, delete-orphan"
    )
    applications: Mapped[list[Application]] = relationship(back_populates="company")


class Contact(Base):
    """A recruiter or HR person named on the company's own website.

    GDPR: only the minimum is stored (name, role, work email, source URL).
    The purge-contacts command deletes these when the job search is over.
    """

    __tablename__ = "contacts"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    name: Mapped[str]
    role: Mapped[str | None]
    email: Mapped[str | None]
    source_url: Mapped[str]
    found_at: Mapped[datetime] = mapped_column(default=utcnow)

    company: Mapped[Company] = relationship(back_populates="contacts")


class Application(Base):
    """One open application to one company."""

    __tablename__ = "applications"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    language: Mapped[Language]
    prompt_version: Mapped[str]  # e.g. "writer_v1"
    model: Mapped[str]
    # What the letter is like, for analytics: opening type, highlighted
    # strengths, word count, target role, personalized (answered the questions?).
    features: Mapped[dict[str, Any] | None]
    ai_text: Mapped[str | None] = mapped_column(Text)  # as written by the model
    final_text: Mapped[str | None] = mapped_column(Text)  # after your edits in Google Docs
    edit_ratio: Mapped[float | None]  # 0.0 = unchanged, 1.0 = completely rewritten
    google_doc_id: Mapped[str | None]
    google_doc_url: Mapped[str | None]
    pdf_path: Mapped[str | None]
    status: Mapped[ApplicationStatus] = mapped_column(default=ApplicationStatus.DRAFT, index=True)
    graph_message_id: Mapped[str | None]  # the Outlook draft
    conversation_id: Mapped[str | None]  # Outlook conversation, used to match replies
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
    sent_at: Mapped[datetime | None]

    company: Mapped[Company] = relationship(back_populates="applications")
    answers: Mapped[list[PersonalizationAnswer]] = relationship(
        back_populates="application",
        cascade="all, delete-orphan",
        order_by="PersonalizationAnswer.id",
    )
    responses: Mapped[list[Response]] = relationship(
        back_populates="application", cascade="all, delete-orphan", order_by="Response.received_at"
    )


class PersonalizationAnswer(Base):
    """Your answer to an interview question. The writer may use these facts."""

    __tablename__ = "personalization_answers"

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"))
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str | None] = mapped_column(Text)  # None = you skipped the question
    answered_at: Mapped[datetime] = mapped_column(default=utcnow)

    application: Mapped[Application] = relationship(back_populates="answers")


class Response(Base):
    """A reply email matched to an application and classified by the LLM."""

    __tablename__ = "responses"

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"))
    graph_message_id: Mapped[str] = mapped_column(unique=True)  # each email is stored once
    received_at: Mapped[datetime]
    category: Mapped[ResponseCategory]
    summary: Mapped[str | None] = mapped_column(Text)
    delay_days: Mapped[float | None]  # days from sending the application to this reply

    application: Mapped[Application] = relationship(back_populates="responses")


class Event(Base):
    """General event log: what happened, when, and which agent did it."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    agent: Mapped[str]  # e.g. "finder", "channel", "writer"
    event: Mapped[str]  # e.g. "company_found", "channel_found"
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id"))
    application_id: Mapped[int | None] = mapped_column(ForeignKey("applications.id"))
    details: Mapped[dict[str, Any] | None]


class LLMCall(Base):
    """Token usage of every LLM call, for cost tracking.

    A table of its own because LLM calls also happen before any application
    exists (research) and for reply emails (classification).
    """

    __tablename__ = "llm_calls"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    agent: Mapped[str]
    model: Mapped[str]
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id"))
    application_id: Mapped[int | None] = mapped_column(ForeignKey("applications.id"))
