"""Test doubles: fake services so that tests never call the real ones."""

from __future__ import annotations

from typing import Any

import httpx
from pydantic import BaseModel

from hakemusagentti.integrations.llm import CallRecord
from hakemusagentti.integrations.web import WebFetcher
from hakemusagentti.integrations.ytj import YtjClient

FORM_CODES = {"OY": "16", "OYJ": "17"}


def raw_company(
    business_id: str,
    name: str = "Testi Oy",
    industry: str = "62100",
    form: str = "OY",
    city: str = "HELSINKI",
    website: str | None = None,
    trade_register_status: str = "1",
    situations: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """A company record in the same shape as the real YTJ API returns."""
    raw: dict[str, Any] = {
        "businessId": {"value": business_id, "source": "3"},
        "names": [{"name": name, "type": "1", "version": 1, "source": "1"}],
        "mainBusinessLine": {"type": industry, "typeCodeSet": "TOIMI4", "source": "2"},
        "companyForms": [{"type": FORM_CODES[form], "version": 1, "source": "1"}],
        "companySituations": situations or [],
        "registeredEntries": [],
        "addresses": [
            {
                "type": 1,
                "postCode": "00100",
                "postOffices": [{"city": city, "languageCode": "1", "municipalityCode": "091"}],
                "source": "0",
            }
        ],
        "tradeRegisterStatus": trade_register_status,
        "status": "2",
        "registrationDate": "2010-05-01",
        "lastModified": "2026-01-01T00:00:00",
    }
    if website:
        raw["website"] = {"url": website, "source": "0"}
    return raw


class FakeYtjApi:
    """In-memory stand-in for the YTJ API, served through httpx.MockTransport.

    Filters like the real API: mainBusinessLine is a substring search, and a
    page number past the last page returns the first page again.
    """

    def __init__(
        self,
        companies: list[dict[str, Any]] | None = None,
        codes: tuple[str, ...] = ("62100", "62200", "64190"),
        page_size: int = 100,
    ) -> None:
        self.companies = companies or []
        self.codes = codes
        self.page_size = page_size
        self.requests: list[httpx.Request] = []
        self.fail_after: int | None = None  # answer HTTP 500 after this many requests
        self.ignore_industry_filter = False  # simulate an API that filters sloppily

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.fail_after is not None and len(self.requests) > self.fail_after:
            return httpx.Response(500, json={"message": "Internal server error"})
        if request.url.path.endswith("/description"):
            lines = [f"{code[:2]}\tToimiala" for code in self.codes]
            lines += [f"{code}\tKuvaus" for code in self.codes]
            return httpx.Response(200, text="\n".join(lines))
        return self._companies_page(request.url.params)

    def _companies_page(self, params: httpx.QueryParams) -> httpx.Response:
        matches = [
            company
            for company in self.companies
            if company["companyForms"][0]["type"] == FORM_CODES[params["companyForm"]]
            and (
                self.ignore_industry_filter
                or params["mainBusinessLine"] in company["mainBusinessLine"]["type"]
            )
            and params["location"].upper()
            == company["addresses"][0]["postOffices"][0]["city"].upper()
        ]
        page = int(params.get("page", 1))
        start = (page - 1) * self.page_size
        if start >= len(matches):
            start = 0  # the real API's quirk: a page past the end returns page 1
        return httpx.Response(
            200,
            json={
                "totalResults": len(matches),
                "companies": matches[start : start + self.page_size],
            },
        )

    def client(self) -> YtjClient:
        http = httpx.Client(transport=httpx.MockTransport(self.handler))
        return YtjClient(http, delay_seconds=0)


class FakeWeb:
    """Fake websites served through httpx.MockTransport.

    pages: address -> HTML (answered with 200), or (status, body, headers).
    robots: origin such as "https://www.esimerkki.fi" -> robots.txt text, or an HTTP
    status code to answer with (missing = 404, i.e. no robots.txt).
    """

    def __init__(
        self,
        pages: dict[str, str | tuple[int, str, dict[str, str]]] | None = None,
        robots: dict[str, str | int] | None = None,
    ) -> None:
        self.pages = pages or {}
        self.robots = robots or {}
        self.requests: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append(url)
        if request.url.path == "/robots.txt":
            robots = self.robots.get(f"{request.url.scheme}://{request.url.host}", 404)
            return (
                httpx.Response(robots)
                if isinstance(robots, int)
                else httpx.Response(200, text=robots)
            )
        page = self.pages.get(url, self.pages.get(url.rstrip("/")))
        if page is None:
            return httpx.Response(404, text="Not found", headers={"content-type": "text/html"})
        if isinstance(page, str):
            return httpx.Response(
                200, text=page, headers={"content-type": "text/html; charset=utf-8"}
            )
        status, body, headers = page
        return httpx.Response(status, text=body, headers=headers)

    def fetcher(
        self, delay_seconds: float = 0, blocked: tuple[str, ...] = ("linkedin.com",)
    ) -> WebFetcher:
        http = httpx.Client(transport=httpx.MockTransport(self.handler))
        return WebFetcher(http, "Hakemusagentti/0.1 (test)", delay_seconds, list(blocked))


class FakeClaude:
    """Stands in for integrations.llm.Claude: returns prepared answers and records calls."""

    def __init__(
        self,
        decision: BaseModel | None = None,
        website_answer: str = "WEBSITE: NONE",
        error: Exception | None = None,
    ) -> None:
        self.decision = decision
        self.website_answer = website_answer
        self.error = error  # raised by structured(): an LLMError or an API error
        self.prompts: list[str] = []
        self.records: list[CallRecord] = []
        self.notes: list[str] = []

    def structured(self, *, agent: str, model: str, prompt: str, **_: Any) -> BaseModel | None:
        self.prompts.append(prompt)
        self.records.append(CallRecord(agent, model, input_tokens=1000, output_tokens=200))
        if self.error:
            raise self.error
        return self.decision

    def ask_with_web_search(self, *, agent: str, model: str, prompt: str, **_: Any) -> str:
        self.prompts.append(prompt)
        self.records.append(CallRecord(agent, model, 3000, 100, web_searches=1))
        return self.website_answer

    def take_records(self) -> list[CallRecord]:
        records, self.records = self.records, []
        return records
