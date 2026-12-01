import pytest
from fakes import FakeClaude, FakeWeb
from sqlalchemy import func, select

from hakemusagentti.agents.channel import (
    ChannelDecision,
    find_channels,
    parse_website_answer,
    purge_contact_data,
)
from hakemusagentti.config import load_settings
from hakemusagentti.integrations.llm import LLMError
from hakemusagentti.models import (
    ChannelType,
    Company,
    CompanyStatus,
    Contact,
    Event,
    LLMCall,
)

SITE = "https://www.esimerkki.fi"
FORM = "https://esimerkki.teamtailor.com/jobs/123-avoin-hakemus"
HOME = """<html><head><title>Esimerkki Oy</title></head><body>
<nav><a href="/palvelut">Palvelut</a> <a href="/ura">Ura</a>
<a href="/yhteystiedot">Yhteystiedot</a>
<a href="https://www.linkedin.com/company/esimerkki">LinkedIn</a></nav>
<p>Esimerkki Oy tekee ohjelmistoja.</p><footer>Esimerkki Oy, Y-tunnus 1234567-8</footer>
</body></html>"""
CAREERS = f"""<html><body><h1>Ura</h1><p>Etsimme aina hyviä tyyppejä.</p>
<a href="{FORM}">Avoin hakemus</a>
<p>Kysy lisää: rekry(at)esimerkki.fi</p></body></html>"""
CONTACT = """<html><body><h1>Yhteystiedot</h1>
<p>HR-päällikkö Maija Meikäläinen, maija.meikalainen@esimerkki.fi</p></body></html>"""


def site(**overrides: str) -> FakeWeb:
    pages = {f"{SITE}/": HOME, f"{SITE}/ura": CAREERS, f"{SITE}/yhteystiedot": CONTACT}
    pages.update({f"{SITE}{path}": html for path, html in overrides.items()})
    return FakeWeb(pages)


def decision(**fields) -> ChannelDecision:
    values = {
        "accepts_open_applications": "yes",
        "channel_type": "ats_form",
        "channel_url_or_address": FORM,
        "evidence_url": f"{SITE}/ura",
        "evidence_quote": "Avoin hakemus",
        "contact_name": None,
        "contact_role": None,
        "reason": "The careers page links to an open application form.",
    }
    return ChannelDecision(**(values | fields))


@pytest.fixture
def settings():
    return load_settings()


@pytest.fixture
def company(session):
    company = Company(business_id="1234567-8", name="Esimerkki Oy", website=f"{SITE}/")
    session.add(company)
    session.commit()
    return company


def run(session, web, claude, settings, **options):
    return find_channels(session, web.fetcher(), claude, settings, limit=10, **options)


def count(session, model) -> int:
    return session.scalar(select(func.count()).select_from(model))


# --- channels that are found ----------------------------------------------------------


def test_open_application_form_is_found_and_saved(session, settings, company):
    web, claude = site(), FakeClaude(decision())

    [result] = run(session, web, claude, settings)

    assert result.status is CompanyStatus.CHANNEL_FOUND
    session.refresh(company)
    assert company.status is CompanyStatus.CHANNEL_FOUND
    assert company.channel_type is ChannelType.ATS_FORM
    assert company.channel_url_or_address == FORM
    assert company.channel_evidence_url == f"{SITE}/ura"
    assert company.channel_evidence_quote == "Avoin hakemus"
    assert company.channel_checked_at is not None
    assert count(session, LLMCall) == 1
    assert session.scalar(select(Event)).details["status"] == "channel_found"
    # What Claude got to read: the careers page, the detected recruiting system...
    assert "Etsimme aina hyviä tyyppejä" in claude.prompts[0]
    assert "Teamtailor" in claude.prompts[0]
    # ...and LinkedIn was never fetched (project rule).
    assert not any("linkedin" in url for url in web.requests)


def test_email_written_as_at_is_accepted(session, settings, company):
    answer = decision(
        channel_type="email",
        channel_url_or_address="rekry@esimerkki.fi",
        evidence_quote="Kysy lisää: rekry(at)esimerkki.fi",
    )
    [result] = run(session, site(), FakeClaude(answer), settings)
    assert result.status is CompanyStatus.CHANNEL_FOUND
    assert result.channel_type is ChannelType.EMAIL
    assert result.address == "rekry@esimerkki.fi"


def test_contact_person_is_saved_with_minimum_data(session, settings, company):
    answer = decision(
        channel_type="contact_person",
        channel_url_or_address="maija.meikalainen@esimerkki.fi",
        evidence_url=f"{SITE}/yhteystiedot",
        evidence_quote="HR-päällikkö Maija Meikäläinen",
        contact_name="Maija Meikäläinen",
        contact_role="HR-päällikkö",
    )
    run(session, site(), FakeClaude(answer), settings)
    contact = session.scalar(select(Contact))
    assert (contact.name, contact.role, contact.email, contact.source_url) == (
        "Maija Meikäläinen",
        "HR-päällikkö",
        "maija.meikalainen@esimerkki.fi",
        f"{SITE}/yhteystiedot",
    )


# --- nothing is guessed -----------------------------------------------------------------


def test_guessed_email_address_is_rejected(session, settings, company):
    answer = decision(channel_type="email", channel_url_or_address="maija@esimerkki.fi")
    [result] = run(session, site(), FakeClaude(answer), settings)
    assert result.status is CompanyStatus.NO_CHANNEL
    assert "does not appear on the fetched pages" in result.reason


def test_made_up_quote_is_rejected(session, settings, company):
    answer = decision(evidence_quote="We love open applications!")
    [result] = run(session, site(), FakeClaude(answer), settings)
    assert result.status is CompanyStatus.NO_CHANNEL
    assert "quote was not found" in result.reason


def test_form_address_must_be_on_the_pages(session, settings, company):
    answer = decision(channel_url_or_address="https://esimerkki.teamtailor.com/jobs/999-guess")
    [result] = run(session, site(), FakeClaude(answer), settings)
    assert result.status is CompanyStatus.NO_CHANNEL


# --- no channel, or no open applications -----------------------------------------------


def test_company_refusing_open_applications_is_skipped(session, settings, company):
    careers = "<html><body><h1>Ura</h1><p>Emme ota vastaan avoimia hakemuksia.</p></body></html>"
    answer = decision(
        accepts_open_applications="no",
        channel_type="none",
        channel_url_or_address=None,
        evidence_quote="Emme ota vastaan avoimia hakemuksia.",
        reason="The company says it does not accept open applications.",
    )
    run(session, site(**{"/ura": careers}), FakeClaude(answer), settings)
    session.refresh(company)
    assert company.status is CompanyStatus.SKIPPED
    assert company.skip_reason == "The company says it does not accept open applications."
    assert company.channel_type is ChannelType.NONE


def test_no_channel_when_claude_finds_none(session, settings, company):
    answer = decision(
        accepts_open_applications="unknown",
        channel_type="none",
        channel_url_or_address=None,
        evidence_url=None,
        evidence_quote=None,
        reason="No careers page or recruiting email.",
    )
    run(session, site(), FakeClaude(answer), settings)
    session.refresh(company)
    assert company.status is CompanyStatus.NO_CHANNEL
    assert company.skip_reason == "No careers page or recruiting email."


def test_claude_error_gives_no_channel_but_tokens_are_saved(session, settings, company):
    claude = FakeClaude(error=LLMError("Claude declined the request"))
    [result] = run(session, site(), claude, settings)
    assert result.status is CompanyStatus.NO_CHANNEL
    assert "declined" in result.reason
    assert count(session, LLMCall) == 1


def test_website_closed_by_robots_txt_gives_no_channel(session, settings, company):
    web = site()
    web.robots = {SITE: "User-agent: *\nDisallow: /\n"}
    claude = FakeClaude(decision())
    [result] = run(session, web, claude, settings)
    assert result.status is CompanyStatus.NO_CHANNEL
    assert "robots.txt" in result.reason
    assert claude.prompts == []  # Claude was not even asked


# --- website from web search -----------------------------------------------------------


def test_website_found_by_search_is_checked_and_saved(session, settings):
    company = Company(business_id="1234567-8", name="Esimerkki Oy")
    session.add(company)
    session.commit()
    claude = FakeClaude(decision(), website_answer=f"Found it.\nWEBSITE: {SITE}/")

    [result] = run(session, site(), claude, settings)

    assert result.website_found_by_search
    assert result.status is CompanyStatus.CHANNEL_FOUND
    session.refresh(company)
    assert company.website == f"{SITE}/"
    assert "1234567-8" in claude.prompts[0]  # the search prompt has the Business ID
    assert session.scalar(select(Event)).details["web_searches"] == 1


def test_search_result_of_another_company_is_rejected(session, settings):
    session.add(Company(business_id="7654321-0", name="Toinen Yritys Oy"))
    session.commit()
    claude = FakeClaude(decision(), website_answer=f"WEBSITE: {SITE}/")
    [result] = run(session, site(), claude, settings)
    assert result.status is CompanyStatus.NO_CHANNEL
    assert "neither the Business ID nor the name" in result.reason


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("WEBSITE: https://www.x.fi", "https://www.x.fi"),
        ("I think it is this.\nWEBSITE: www.x.fi.", "https://www.x.fi"),
        ("WEBSITE: <https://x.fi/>", "https://x.fi/"),
        ("WEBSITE: NONE", None),
        ("I could not find it.", None),
    ],
)
def test_parse_website_answer(answer, expected):
    assert parse_website_answer(answer) == expected


# --- crawling ----------------------------------------------------------------------------


def test_page_budget_is_respected(session, settings, company):
    settings.channel.max_pages_per_company = 2
    claude = FakeClaude(decision())
    run(session, site(), claude, settings)
    assert claude.prompts[0].count("=== PAGE") == 2  # the home page and the careers page


def test_common_careers_addresses_are_tried_when_home_page_has_no_links(session, settings, company):
    web = site(**{"/": "<html><body><p>Esimerkki Oy. Y-tunnus 1234567-8</p></body></html>"})
    claude = FakeClaude(decision())
    run(session, web, claude, settings)
    assert f"{SITE}/ura" in web.requests
    assert "Etsimme aina hyviä tyyppejä" in claude.prompts[0]


# --- dry run, order, GDPR -----------------------------------------------------------------


def test_dry_run_writes_nothing(session, settings, company):
    [result] = run(session, site(), FakeClaude(decision()), settings, dry_run=True)
    assert result.status is CompanyStatus.CHANNEL_FOUND  # the answer is shown...
    session.refresh(company)
    assert company.status is CompanyStatus.NEW  # ...but nothing is saved
    assert count(session, LLMCall) == count(session, Event) == count(session, Contact) == 0


def test_only_new_companies_are_checked(session, settings):
    session.add(Company(business_id="1111111-1", name="Valmis Oy", status=CompanyStatus.SKIPPED))
    session.commit()
    assert run(session, site(), FakeClaude(decision()), settings) == []


def test_purge_contact_data_removes_personal_data(session, settings, company):
    answer = decision(
        channel_type="contact_person",
        channel_url_or_address="maija.meikalainen@esimerkki.fi",
        evidence_url=f"{SITE}/yhteystiedot",
        evidence_quote="HR-päällikkö Maija Meikäläinen",
        contact_name="Maija Meikäläinen",
        contact_role="HR-päällikkö",
    )
    run(session, site(), FakeClaude(answer), settings)

    assert purge_contact_data(session) == (1, 1)

    session.refresh(company)
    assert count(session, Contact) == 0
    assert company.channel_url_or_address is None
    assert company.channel_evidence_quote is None
    assert company.channel_type is ChannelType.CONTACT_PERSON  # what kind of channel it was stays
