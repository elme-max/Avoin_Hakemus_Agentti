"""Client for the PRH YTJ open data API v3 (https://avoindata.prh.fi).

Things learned by exploring the API (details in docs/ytj-api.md):

- /companies returns at most 100 companies per page, plus `totalResults`.
- A page number past the last page returns the FIRST page again, so paging
  must stop based on `totalResults`, or it would loop forever.
- `mainBusinessLine` is a substring search: "62" also matches 46462. We query
  with exact 5-digit codes and still check the code ourselves.
- `location` matches the city of the company's street or postal address.
- Industry codes have been TOL 2025 (code list TOIMI4) since 2026-01-01.

Data source: PRH, YTJ open data, license CC BY 4.0.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from typing import Any, Self

import httpx

from hakemusagentti.config import HttpSettings

BASE_URL = "https://avoindata.prh.fi/opendata-ytj-api/v3"
PAGE_SIZE = 100  # fixed by the API
INDUSTRY_CODE_LIST = "TOIMI4"  # TOL 2025 industry codes
COMPANY_FORMS = {"16": "OY", "17": "OYJ"}  # from the YRMU code list (only those we use)
OPEN_SITUATIONS = {"SANE", "SELTILA", "KONK"}  # restructuring, liquidation, bankruptcy
REGISTERED = "1"  # tradeRegisterStatus: registered in the Trade Register (REK_KDI)
VALID_BUSINESS_ID = "2"  # status: valid Business ID (STATUS3)
OFFICIAL_NAME = "1"  # name type: company name, not a parallel or auxiliary name (TLAJI)
FINNISH = "1"  # languageCode in descriptions and post offices


@dataclass(frozen=True)
class YtjCompany:
    """The parts of a YTJ company record that we use."""

    business_id: str
    name: str
    industry_code: str | None
    municipality: str | None
    company_form: str | None
    registration_date: date | None
    website: str | None
    is_active: bool


def parse_company(raw: dict[str, Any]) -> YtjCompany:
    """Turn one company record of the API into a YtjCompany."""
    business_id = raw["businessId"]["value"]
    return YtjCompany(
        business_id=business_id,
        name=_current_name(raw.get("names", [])) or business_id,
        industry_code=(raw.get("mainBusinessLine") or {}).get("type"),
        municipality=_city(raw.get("addresses", [])),
        company_form=_current_form(raw.get("companyForms", [])),
        registration_date=_date(raw.get("registrationDate")),
        website=_normalize_website((raw.get("website") or {}).get("url")),
        is_active=_is_active(raw),
    )


def _current_name(names: list[dict[str, Any]]) -> str | None:
    current = [name for name in names if not name.get("endDate")]
    official = [name for name in current if name.get("type") == OFFICIAL_NAME]
    candidates = official or current or names
    return candidates[0]["name"] if candidates else None


def _current_form(forms: list[dict[str, Any]]) -> str | None:
    current = [form for form in forms if not form.get("endDate")]
    if not current:
        return None
    code = current[0]["type"]
    return COMPANY_FORMS.get(code, code)


def _city(addresses: list[dict[str, Any]]) -> str | None:
    # Prefer the street address (type 1) to the postal address (type 2).
    for address in sorted(addresses, key=lambda address: address.get("type", 9)):
        for post_office in address.get("postOffices", []):
            if post_office.get("languageCode") == FINNISH and post_office.get("city"):
                return post_office["city"].title()  # "HELSINKI" -> "Helsinki"
    return None


def _date(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def _normalize_website(url: str | None) -> str | None:
    """YTJ stores e.g. "www.nokia.com". We want a URL that can be fetched."""
    if not url or not url.strip():
        return None
    url = url.strip()
    return url if url.lower().startswith(("http://", "https://")) else f"https://{url}"


def _is_active(raw: dict[str, Any]) -> bool:
    """Registered, valid Business ID, not dissolved, no bankruptcy or liquidation going on."""
    if raw.get("tradeRegisterStatus") != REGISTERED or raw.get("status") != VALID_BUSINESS_ID:
        return False
    if raw.get("endDate"):
        return False
    return not any(
        situation.get("type") in OPEN_SITUATIONS and not situation.get("endDate")
        for situation in raw.get("companySituations", [])
    )


class YtjClient:
    """Small, polite client: waits `delay_seconds` between requests."""

    def __init__(self, http: httpx.Client, delay_seconds: float) -> None:
        self.http = http
        self.delay_seconds = delay_seconds
        self.request_count = 0
        self._last_request_at: float | None = None

    @classmethod
    def create(cls, settings: HttpSettings) -> Self:
        http = httpx.Client(
            headers={"User-Agent": settings.user_agent},
            timeout=settings.timeout_seconds,
            follow_redirects=True,
        )
        return cls(http, delay_seconds=settings.delay_seconds)

    # `with YtjClient.create(...) as ytj:` closes the connection at the end.
    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.http.close()

    def _get(self, path: str, params: dict[str, str | int]) -> httpx.Response:
        if self._last_request_at is not None:
            remaining = self.delay_seconds - (time.monotonic() - self._last_request_at)
            if remaining > 0:
                time.sleep(remaining)
        try:
            response = self.http.get(f"{BASE_URL}{path}", params=params)
        finally:
            self._last_request_at = time.monotonic()
            self.request_count += 1
        response.raise_for_status()  # 4xx/5xx -> httpx.HTTPStatusError
        return response

    def industry_codes(self) -> list[str]:
        """All TOL industry codes (2 to 5 digits), e.g. "62", "621", "62100"."""
        text = self._get("/description", {"code": INDUSTRY_CODE_LIST, "lang": "fi"}).text
        # One code per line: "62100<TAB>Ohjelmistojen suunnittelu ja valmistus"
        return [line.split("\t")[0].strip() for line in text.splitlines() if line.strip()]

    def iter_companies(
        self, *, location: str, company_form: str, business_line: str
    ) -> Iterator[YtjCompany]:
        """Yield matching companies. The next page is fetched only when it is needed."""
        page = 1
        while True:
            params = {
                "location": location,
                "companyForm": company_form,
                "mainBusinessLine": business_line,
                "page": page,
            }
            data = self._get("/companies", params).json()
            for raw in data["companies"]:
                yield parse_company(raw)
            if not data["companies"] or page * PAGE_SIZE >= data["totalResults"]:
                return
            page += 1
