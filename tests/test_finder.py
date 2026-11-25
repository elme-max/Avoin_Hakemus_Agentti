import pytest
from fakes import FakeYtjApi, raw_company
from sqlalchemy import func, select

from hakemusagentti.agents.finder import expand_industry_codes, find_companies
from hakemusagentti.config import FinderSettings
from hakemusagentti.integrations import ytj
from hakemusagentti.models import Company, CompanyStatus, Event

SETTINGS = FinderSettings(municipalities=["Helsinki"], industry_codes=["62"], company_forms=["OY"])


def count(session, model) -> int:
    return session.scalar(select(func.count()).select_from(model))


def test_expand_industry_codes():
    all_codes = ["62", "621", "6210", "62100", "62200", "64190", "46462"]
    assert expand_industry_codes(["62", "64190"], all_codes) == {
        "62": ["62100", "62200"],
        "64190": ["64190"],
    }
    with pytest.raises(ValueError, match="'99'"):
        expand_industry_codes(["99"], all_codes)


def test_saves_new_companies_and_skips_known_ones(session):
    session.add(Company(business_id="0000001-1", name="Vanha Oy"))
    session.commit()
    api = FakeYtjApi(
        [
            raw_company("0000001-1", name="Vanha Oy"),
            raw_company("0000002-2", name="Uusi Oy", website="www.uusi.fi"),
            raw_company("0000003-3", name="Toinen Oy", industry="62200"),
        ]
    )

    result = find_companies(session, api.client(), SETTINGS, limit=10)

    assert [c.business_id for c in result.new_companies] == ["0000002-2", "0000003-3"]
    assert result.already_known == 1
    saved = session.scalar(select(Company).where(Company.business_id == "0000002-2"))
    assert saved.status is CompanyStatus.NEW
    assert saved.municipality == "Helsinki"
    assert saved.website == "https://www.uusi.fi"
    assert session.scalar(select(Event)).details["new"] == 2


def test_second_run_adds_no_duplicates(session):
    api = FakeYtjApi([raw_company("0000001-1"), raw_company("0000002-2")])
    find_companies(session, api.client(), SETTINGS, limit=10)

    result = find_companies(session, api.client(), SETTINGS, limit=10)

    assert result.new_companies == []
    assert result.already_known == 2
    assert count(session, Company) == 2


def test_limit_is_respected(session):
    api = FakeYtjApi([raw_company(f"000000{i}-0") for i in range(5)])
    result = find_companies(session, api.client(), SETTINGS, limit=3)
    assert len(result.new_companies) == 3
    assert count(session, Company) == 3


def test_dry_run_writes_nothing(session):
    api = FakeYtjApi([raw_company("0000001-1")])
    result = find_companies(session, api.client(), SETTINGS, limit=10, dry_run=True)
    assert len(result.new_companies) == 1
    assert count(session, Company) == 0
    assert count(session, Event) == 0


def test_industries_take_turns(session):
    settings = FinderSettings(industry_codes=["62", "64"], company_forms=["OY"])
    software = [raw_company(f"000000{i}-6", industry="62100") for i in range(3)]
    banks = [raw_company(f"000000{i}-4", industry="64190") for i in range(3)]
    api = FakeYtjApi(software + banks)

    result = find_companies(session, api.client(), settings, limit=4)

    assert [c.industry_code for c in result.new_companies] == ["62100", "64190"] * 2


def test_public_companies_come_first(session):
    settings = FinderSettings(industry_codes=["62"], company_forms=["OYJ", "OY"])
    api = FakeYtjApi([raw_company("0000001-1", form="OY"), raw_company("0000002-2", form="OYJ")])
    result = find_companies(session, api.client(), settings, limit=1)
    assert result.new_companies[0].company_form == "OYJ"


def test_inactive_and_wrong_industry_are_skipped(session):
    api = FakeYtjApi(
        [
            raw_company("0000001-1", trade_register_status="4"),  # ceased
            raw_company("0000002-2", industry="46462"),  # wholesale, not software
            raw_company("0000003-3"),
        ]
    )
    api.ignore_industry_filter = True  # even if the API returns wrong industries...
    result = find_companies(session, api.client(), SETTINGS, limit=10)
    assert [c.business_id for c in result.new_companies] == ["0000003-3"]  # ...we filter
    assert result.not_matching >= 2


def test_api_error_keeps_what_was_found(session, monkeypatch):
    monkeypatch.setattr(ytj, "PAGE_SIZE", 2)
    api = FakeYtjApi([raw_company(f"000000{i}-0") for i in range(3)], page_size=2)
    api.fail_after = 2  # code list and the first page work, the second page fails

    result = find_companies(session, api.client(), SETTINGS, limit=10)

    assert "stopped early" in result.error
    assert count(session, Company) == 2
    assert session.scalar(select(Event)).details["error"] == result.error
