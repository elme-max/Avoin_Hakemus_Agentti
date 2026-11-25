import json
import socket
from datetime import date
from pathlib import Path

import httpx
import pytest
from fakes import FakeYtjApi, raw_company

from hakemusagentti.integrations import ytj
from hakemusagentti.integrations.ytj import YtjClient, parse_company

DATA = Path(__file__).parent / "data"


def test_network_is_blocked_in_tests():
    with pytest.raises(RuntimeError, match="must not use the network"):
        socket.socket().connect(("127.0.0.1", 9))


# --- parsing --------------------------------------------------------------------


def test_parse_real_company_record():
    # A real record from the API (Nokia Oyj), saved as a test fixture.
    raw = json.loads((DATA / "ytj_company_nokia.json").read_text(encoding="utf-8"))
    company = parse_company(raw)
    assert company.business_id == "0112038-9"
    assert company.name == "Nokia Oyj"  # current official name, not the old "Oy Nokia Ab"
    assert company.industry_code == "70100"
    assert company.municipality == "Espoo"
    assert company.company_form == "OYJ"
    assert company.registration_date == date(1896, 12, 19)
    assert company.website == "https://www.nokia.com"
    assert company.is_active


@pytest.mark.parametrize(
    "overrides",
    [
        {"trade_register_status": "4"},  # ceased
        {"situations": [{"type": "KONK", "source": "1"}]},  # bankruptcy going on
        {"situations": [{"type": "SELTILA", "source": "1"}]},  # liquidation going on
    ],
)
def test_inactive_companies_are_recognized(overrides):
    assert not parse_company(raw_company("0000001-1", **overrides)).is_active


def test_ended_bankruptcy_does_not_make_company_inactive():
    situation = {"type": "KONK", "endDate": "2015-01-01", "source": "1"}
    assert parse_company(raw_company("0000001-1", situations=[situation])).is_active


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ("www.esimerkki.fi", "https://www.esimerkki.fi"),
        ("http://esimerkki.fi", "http://esimerkki.fi"),
        ("  ", None),
    ],
)
def test_website_gets_a_scheme(stored, expected):
    assert parse_company(raw_company("0000001-1", website=stored)).website == expected


# --- the HTTP client ------------------------------------------------------------------


def test_client_sends_user_agent_and_filters():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"totalResults": 0, "companies": []})

    http = httpx.Client(transport=httpx.MockTransport(handler), headers={"User-Agent": "Test/1"})
    client = YtjClient(http, delay_seconds=0)
    list(client.iter_companies(location="Helsinki", company_form="OY", business_line="62100"))

    request = seen[0]
    assert request.headers["User-Agent"] == "Test/1"
    assert request.url.path == "/opendata-ytj-api/v3/companies"
    assert request.url.params["mainBusinessLine"] == "62100"
    assert request.url.params["location"] == "Helsinki"


def test_pages_are_fetched_only_when_needed(monkeypatch):
    monkeypatch.setattr(ytj, "PAGE_SIZE", 2)
    api = FakeYtjApi([raw_company(f"000000{i}-0") for i in range(5)], page_size=2)
    client = api.client()

    companies = client.iter_companies(location="Helsinki", company_form="OY", business_line="62100")
    first = next(companies)  # only the first page is needed for this
    assert first.business_id == "0000000-0"
    assert len(api.requests) == 1

    rest = list(companies)
    assert len(rest) == 4
    assert len(api.requests) == 3  # 5 companies, 2 per page; never asks for a 4th page


def test_client_waits_between_requests(monkeypatch):
    sleeps = []
    monkeypatch.setattr(ytj.time, "sleep", sleeps.append)
    api = FakeYtjApi()
    client = YtjClient(httpx.Client(transport=httpx.MockTransport(api.handler)), delay_seconds=1.0)

    client.industry_codes()
    client.industry_codes()

    assert len(sleeps) == 1  # no wait before the first request, one before the second
    assert 0.9 < sleeps[0] <= 1.0


def test_industry_codes_are_read_from_the_code_list():
    assert FakeYtjApi(codes=("62100", "64190")).client().industry_codes() == [
        "62",
        "64",
        "62100",
        "64190",
    ]


def test_server_error_raises():
    api = FakeYtjApi()
    api.fail_after = 0
    with pytest.raises(httpx.HTTPStatusError):
        api.client().industry_codes()
