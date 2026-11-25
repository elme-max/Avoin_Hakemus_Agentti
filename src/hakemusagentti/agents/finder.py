"""Finder agent: finds new companies in the YTJ open data and saves them.

Each configured industry is its own "stream" of candidate companies. The
streams take turns (round-robin), so that a run of 50 companies gives a mix
of industries instead of 50 software companies. The streams are generators:
an API page is fetched only when a stream actually needs more companies.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from hakemusagentti.config import FinderSettings
from hakemusagentti.integrations.ytj import YtjClient, YtjCompany
from hakemusagentti.models import Company, Event


@dataclass
class FindResult:
    new_companies: list[YtjCompany] = field(default_factory=list)
    checked: int = 0  # companies looked at
    already_known: int = 0  # already in the database
    not_matching: int = 0  # inactive, or wrong company form or industry
    error: str | None = None  # set when an API error stopped the search early


def expand_industry_codes(configured: list[str], all_codes: list[str]) -> dict[str, list[str]]:
    """Map each configured code to the exact 5-digit codes it covers.

    "62" -> ["62100", "62200", "62900"], and "62100" -> ["62100"].
    """
    five_digit = sorted(code for code in all_codes if len(code) == 5)
    expanded = {}
    for prefix in configured:
        codes = [code for code in five_digit if code.startswith(prefix)]
        if not codes:
            raise ValueError(f"No TOL industry code starts with {prefix!r}")
        expanded[prefix] = codes
    return expanded


def find_companies(
    session: Session,
    ytj: YtjClient,
    settings: FinderSettings,
    limit: int,
    dry_run: bool = False,
    on_found: Callable[[YtjCompany], None] | None = None,
) -> FindResult:
    """Find up to `limit` new, active companies and save them (unless dry_run).

    on_found is called for every new company as soon as it is found, e.g. to
    show progress: the YTJ API takes a few seconds per request.
    """
    result = FindResult()
    known_ids = set(session.scalars(select(Company.business_id)))
    try:
        industries = expand_industry_codes(settings.industry_codes, ytj.industry_codes())
        streams = [
            _candidates(ytj, settings, prefix, codes, known_ids, result)
            for prefix, codes in industries.items()
        ]
        for company in _round_robin(streams):
            result.new_companies.append(company)
            known_ids.add(company.business_id)  # the same company can come up twice
            if on_found:
                on_found(company)
            if len(result.new_companies) >= limit:
                break
    except httpx.HTTPError as error:
        # Keep what was found so far; the caller reports the error.
        result.error = f"YTJ API error, the search stopped early: {error}"

    if not dry_run:
        _save(session, result)
    return result


def _candidates(
    ytj: YtjClient,
    settings: FinderSettings,
    prefix: str,
    codes: list[str],
    known_ids: set[str],
    result: FindResult,
) -> Iterator[YtjCompany]:
    """New, active companies of one industry, in the order YTJ returns them."""
    for company_form in settings.company_forms:
        for municipality in settings.municipalities:
            for code in codes:
                companies = ytj.iter_companies(
                    location=municipality, company_form=company_form, business_line=code
                )
                for company in companies:
                    result.checked += 1
                    if company.business_id in known_ids:
                        result.already_known += 1
                    elif not _matches(company, settings, prefix):
                        result.not_matching += 1
                    else:
                        yield company


def _matches(company: YtjCompany, settings: FinderSettings, prefix: str) -> bool:
    # Double-check the API's filtering: its industry search is a substring search.
    return (
        company.is_active
        and company.company_form in settings.company_forms
        and (company.industry_code or "").startswith(prefix)
    )


def _round_robin(streams: list[Iterator[YtjCompany]]) -> Iterator[YtjCompany]:
    """Take one item from each stream in turn, until every stream is empty."""
    active = list(streams)
    while active:
        for stream in list(active):
            item = next(stream, None)
            if item is None:
                active.remove(stream)
            else:
                yield item


def _save(session: Session, result: FindResult) -> None:
    for found in result.new_companies:
        session.add(
            Company(
                business_id=found.business_id,
                name=found.name,
                industry_code=found.industry_code,
                municipality=found.municipality,
                company_form=found.company_form,
                registration_date=found.registration_date,
                website=found.website,
            )
        )
    session.add(
        Event(
            agent="finder",
            event="find_run",
            details={
                "new": len(result.new_companies),
                "checked": result.checked,
                "already_known": result.already_known,
                "not_matching": result.not_matching,
                "error": result.error,
            },
        )
    )
    session.commit()
