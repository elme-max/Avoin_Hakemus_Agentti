from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.schema import CreateTable

from hakemusagentti.db import init_db
from hakemusagentti.models import (
    Application,
    ApplicationStatus,
    Base,
    Company,
    CompanyStatus,
    Event,
    Language,
    LLMCall,
    PersonalizationAnswer,
    Response,
    ResponseCategory,
    utcnow,
)

EXPECTED_TABLES = {
    "companies",
    "contacts",
    "applications",
    "personalization_answers",
    "responses",
    "events",
    "llm_calls",
}


def make_company(**overrides) -> Company:
    return Company(**({"business_id": "1234567-8", "name": "Esimerkki Oy"} | overrides))


def make_application(company: Company, **overrides) -> Application:
    values = {"language": Language.FI, "prompt_version": "writer_v1", "model": "claude-sonnet-5-5"}
    return Application(company=company, **(values | overrides))


def test_init_db_creates_all_tables_and_is_safe_to_rerun(engine):
    assert set(inspect(engine).get_table_names()) == EXPECTED_TABLES
    created, already_existing = init_db(engine)  # second run
    assert created == []
    assert set(already_existing) == EXPECTED_TABLES


def test_new_company_gets_defaults(session):
    company = make_company()
    session.add(company)
    session.commit()  # commit expires the object: the next reads come from the database
    assert company.status is CompanyStatus.NEW
    assert company.created_at.tzinfo is not None


def test_status_is_stored_as_its_value(session):
    session.add(make_company(status=CompanyStatus.CHANNEL_FOUND))
    session.commit()
    assert session.execute(text("SELECT status FROM companies")).scalar_one() == "channel_found"


def test_unknown_status_is_rejected(session):
    session.add(make_company(status="chanel_found"))  # typo
    with pytest.raises(StatementError, match="not among the defined enum values"):
        session.commit()


def test_business_id_is_unique(session):
    session.add_all([make_company(), make_company(name="Kopio Oy")])
    with pytest.raises(IntegrityError):
        session.commit()


def test_foreign_keys_are_enforced(session):
    session.add(
        Application(company_id=999, language=Language.FI, prompt_version="writer_v1", model="m")
    )
    with pytest.raises(IntegrityError):
        session.commit()


def test_datetimes_come_back_as_utc(session):
    helsinki_noon = datetime(2026, 11, 25, 12, 0, tzinfo=timezone(timedelta(hours=2)))
    company = make_company(channel_checked_at=helsinki_noon)
    session.add(company)
    session.commit()
    session.expire_all()  # force a fresh read from the database
    assert company.channel_checked_at == helsinki_noon  # the same moment in time...
    assert company.channel_checked_at.utcoffset() == timedelta(0)  # ...expressed in UTC
    assert company.channel_checked_at.hour == 10


def test_naive_datetime_is_rejected(session):
    session.add(make_company(channel_checked_at=datetime(2026, 11, 25, 12, 0)))
    with pytest.raises(StatementError, match="Naive datetime"):
        session.commit()


def test_application_with_answers_and_reply(session):
    company = make_company()
    application = make_application(
        company, features={"opening": "company_news", "word_count": 240, "personalized": True}
    )
    application.answers.append(PersonalizationAnswer(question="Miksi tämä yritys?", answer="Koska"))
    application.answers.append(PersonalizationAnswer(question="Yhteys yritykseen?", answer=None))
    application.responses.append(
        Response(
            graph_message_id="msg-1", received_at=utcnow(), category=ResponseCategory.INTERVIEW
        )
    )
    session.add(company)
    session.commit()
    session.expire_all()

    assert application.status is ApplicationStatus.DRAFT
    assert application.features["personalized"] is True
    assert [answer.answer for answer in application.answers] == ["Koska", None]  # None = skipped
    assert company.applications[0].responses[0].category is ResponseCategory.INTERVIEW


def test_event_and_llm_call_can_point_to_company_and_application(session):
    company = make_company()
    application = make_application(company)
    session.add(company)
    session.flush()  # sends the INSERTs so that the ids exist, without committing
    session.add_all(
        [
            Event(
                agent="writer",
                event="draft_created",
                company_id=company.id,
                application_id=application.id,
                details={"words": 240},
            ),
            LLMCall(
                agent="writer",
                model="claude-sonnet-5-5",
                input_tokens=5000,
                output_tokens=900,
                company_id=company.id,
                application_id=application.id,
            ),
        ]
    )
    session.commit()
    assert session.execute(text("SELECT SUM(input_tokens) FROM llm_calls")).scalar_one() == 5000


def test_schema_is_portable_to_postgresql():
    # Render the CREATE TABLE statements for PostgreSQL without any server.
    ddl = "\n".join(
        str(CreateTable(table).compile(dialect=postgresql.dialect()))
        for table in Base.metadata.sorted_tables
    )
    assert "TIMESTAMP WITH TIME ZONE" in ddl
    assert "ENUM" not in ddl.upper()  # statuses are plain VARCHAR, no native enum types
