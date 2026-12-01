"""Channel agent: finds the official way a company receives open applications.

Runs for every new company BEFORE research and writing:

1. Website: from YTJ, or found with Claude's web search and then checked
   (the page must show the Business ID or the company's name).
2. Pages: the home page, then careers, contact and open application pages
   (robots.txt respected, at most `max_pages_per_company`).
3. Decision: Claude reads the pages and picks a channel (structured output).
4. Verification in code: the email or form URL must appear on a fetched page
   and the evidence quote must be found word for word. Nothing is guessed.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urljoin, urlsplit

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from hakemusagentti.config import Settings
from hakemusagentti.integrations.llm import CallRecord, Claude, LLMError
from hakemusagentti.integrations.web import FetchError, Link, Page, WebFetcher
from hakemusagentti.models import (
    ChannelType,
    Company,
    CompanyStatus,
    Contact,
    Event,
    LLMCall,
    utcnow,
)
from hakemusagentti.prompts import load_prompt

CHANNEL_PROMPT = "channel_v1"
WEBSITE_PROMPT = "website_search_v1"
PAGE_TEXT_LIMIT = 6000  # characters of text per page sent to Claude
LINKS_PER_PAGE = 30

# Recruiting systems (ATS): domain -> name. Seeing one is a strong hint of a form.
ATS_SYSTEMS = {
    "teamtailor.com": "Teamtailor",
    "rekrytointi.com": "Laura",
    "laura.fi": "Laura",
    "myworkdayjobs.com": "Workday",
    "myworkdaysite.com": "Workday",
    "reachmee.com": "ReachMee",
    "recruitee.com": "Recruitee",
    "smartrecruiters.com": "SmartRecruiters",
    "jobylon.com": "Jobylon",
    "varbi.com": "Varbi",
    "hr-manager.net": "HR-Manager",
    "talentadore.com": "Talentadore",
    "lever.co": "Lever",
    "greenhouse.io": "Greenhouse",
    "personio.com": "Personio",
    "personio.de": "Personio",
    "workable.com": "Workable",
    "successfactors.com": "SAP SuccessFactors",
    "successfactors.eu": "SAP SuccessFactors",
    "taleo.net": "Oracle Taleo",
}
OPEN_APPLICATION_WORDS = ("avoin hakemus", "avoimen hakemuksen", "open application", "spontaneous")
CAREER_WORDS = (
    "ura", "rekry", "työpaik", "tyopaik", "töihin", "toihin", "tule meille", "liity", "career",
    "jobs", "join us", "work with us", "vacanc", "open position", "karriär", "lediga jobb",
)  # fmt: skip
CONTACT_WORDS = ("yhteystied", "ota yhteyttä", "contact", "kontakt")
# Tried only when the home page has no careers link (e.g. a site built with JavaScript)
FALLBACK_PATHS = ("/ura", "/rekry", "/careers", "/tyopaikat")
FILE_SUFFIXES = (".pdf", ".jpg", ".jpeg", ".png", ".zip", ".doc", ".docx", ".xls", ".xlsx")
LEGAL_WORDS = {"oy", "oyj", "ab", "abp", "ltd", "plc", "inc", "corp", "corporation", "osakeyhtiö"}


class ChannelDecision(BaseModel):
    """Claude's answer. Every field is checked against the fetched pages in code."""

    accepts_open_applications: Literal["yes", "no", "unknown"]
    channel_type: Literal["ats_form", "email", "contact_person", "none"]
    channel_url_or_address: str | None = Field(
        description="Form URL or email address, copied exactly from the material"
    )
    evidence_url: str | None = Field(description="Address of the page where the channel was seen")
    evidence_quote: str | None = Field(description="Words copied exactly from that page")
    contact_name: str | None
    contact_role: str | None
    reason: str = Field(description="One short sentence in English")


@dataclass
class ChannelResult:
    """The outcome for one company. Saved to the database unless it is a dry run."""

    company: Company
    status: CompanyStatus
    reason: str
    channel_type: ChannelType = ChannelType.NONE
    address: str | None = None
    evidence_url: str | None = None
    evidence_quote: str | None = None
    contact_name: str | None = None
    contact_role: str | None = None
    website: str | None = None
    website_found_by_search: bool = False
    pages: list[str] = field(default_factory=list)
    calls: list[CallRecord] = field(default_factory=list)


def find_channels(
    session: Session,
    web: WebFetcher,
    claude: Claude,
    settings: Settings,
    limit: int,
    dry_run: bool = False,
    on_result: Callable[[ChannelResult], None] | None = None,
) -> list[ChannelResult]:
    """Check the channel of up to `limit` new companies, oldest first."""
    companies = session.scalars(
        select(Company).where(Company.status == CompanyStatus.NEW).order_by(Company.id).limit(limit)
    ).all()
    results = []
    for company in companies:
        result = check_company(company, web, claude, settings)
        result.calls = claude.take_records()
        if not dry_run:
            _save(session, result)  # one company at a time: a crash later loses nothing
        results.append(result)
        if on_result:
            on_result(result)
    return results


def check_company(
    company: Company, web: WebFetcher, claude: Claude, settings: Settings
) -> ChannelResult:
    """Find and verify the channel of one company. Does not write to the database."""

    def no_channel(reason: str, **details: object) -> ChannelResult:
        return ChannelResult(company, CompanyStatus.NO_CHANNEL, reason, **details)

    found_by_search = False
    if company.website:
        try:
            home = web.fetch(company.website)
        except FetchError as error:
            return no_channel(f"The website could not be read: {error}", website=company.website)
    else:
        home, problem = _search_website(company, web, claude, settings)
        if home is None:
            return no_channel(problem)
        found_by_search = True

    website = home.url
    pages = _crawl(home, web, settings.channel.max_pages_per_company)
    visited = [page.url for page in pages]
    try:
        decision = claude.structured(
            agent="channel",
            model=settings.models.channel,
            system=load_prompt(settings.paths.prompts_dir, CHANNEL_PROMPT),
            prompt=describe_pages(company, pages),
            output_type=ChannelDecision,
        )
    except LLMError as error:
        return no_channel(
            f"Claude gave no usable answer: {error}",
            website=website,
            website_found_by_search=found_by_search,
            pages=visited,
        )

    common = {"website": website, "website_found_by_search": found_by_search, "pages": visited}
    problem = verify_decision(decision, pages)
    if problem:
        return no_channel(f"The answer could not be verified: {problem}", **common)
    evidence = {"evidence_url": decision.evidence_url, "evidence_quote": decision.evidence_quote}
    if decision.accepts_open_applications == "no":
        return ChannelResult(company, CompanyStatus.SKIPPED, decision.reason, **evidence, **common)
    if decision.channel_type == "none":
        return no_channel(decision.reason, **common)
    is_email = decision.channel_type in ("email", "contact_person")
    address = decision.channel_url_or_address or ""
    return ChannelResult(
        company,
        CompanyStatus.CHANNEL_FOUND,
        decision.reason,
        channel_type=ChannelType(decision.channel_type),
        address=address.strip().lower() if is_email else address.strip(),
        contact_name=decision.contact_name if decision.channel_type == "contact_person" else None,
        contact_role=decision.contact_role if decision.channel_type == "contact_person" else None,
        **evidence,
        **common,
    )


# --- 1. website ------------------------------------------------------------------


def _search_website(
    company: Company, web: WebFetcher, claude: Claude, settings: Settings
) -> tuple[Page | None, str]:
    """Find the website with web search and check that it belongs to this company."""
    prompt = load_prompt(
        settings.paths.prompts_dir,
        WEBSITE_PROMPT,
        name=company.name,
        business_id=company.business_id,
        municipality=company.municipality or "Finland",
    )
    try:
        answer = claude.ask_with_web_search(
            agent="website_search",
            model=settings.models.channel,
            prompt=prompt,
            max_searches=settings.channel.max_web_searches,
            blocked_domains=settings.channel.search_blocked_domains,
        )
    except LLMError as error:
        return None, f"No website in YTJ, and the web search failed: {error}"
    candidate = parse_website_answer(answer)
    if candidate is None:
        return None, "No website in YTJ, and the web search found none."
    try:
        home = web.fetch(candidate)
    except FetchError as error:
        return None, f"The website found by search could not be read: {error}"
    if not belongs_to(company, home):
        return (
            None,
            f"The site found by search ({candidate}) shows neither the Business ID nor the name.",
        )
    return home, ""


def parse_website_answer(answer: str) -> str | None:
    """Read "WEBSITE: https://..." (the last line of the answer). NONE -> None."""
    matches = re.findall(r"WEBSITE:\s*(\S+)", answer)
    if not matches or matches[-1].upper().startswith("NONE"):
        return None
    url = matches[-1].strip("<>()[].,;'\"")
    return url if url.lower().startswith(("http://", "https://")) else f"https://{url}"


def belongs_to(company: Company, page: Page) -> bool:
    """Does the page show the company's Business ID, or every word of its name?"""
    if company.business_id in page.business_ids:
        return True
    words = [
        word
        for word in re.findall(r"\w+", company.name.casefold())
        if word not in LEGAL_WORDS and len(word) >= 3
    ]
    text = page.text.casefold()
    return bool(words) and all(word in text for word in words)


# --- 2. pages ------------------------------------------------------------------------


def link_score(link: Link) -> int:
    """How promising a link is: 3 = open application or ATS, 2 = careers, 1 = contact."""
    text = f"{link.text} {link.url}".casefold()
    host = (urlsplit(link.url).hostname or "").lower()
    if any(host == domain or host.endswith(f".{domain}") for domain in ATS_SYSTEMS):
        return 3
    if any(word in text for word in OPEN_APPLICATION_WORDS):
        return 3
    if any(word in text for word in CAREER_WORDS):
        return 2
    if any(word in text for word in CONTACT_WORDS):
        return 1
    return 0


def _crawl(home: Page, web: WebFetcher, max_pages: int) -> list[Page]:
    """Fetch the most promising pages, best first. Unfetchable pages are skipped."""
    site = _base_domain(home.url)
    pages = [home]
    seen = {home.url}
    queue = _candidates(home, site)
    if not any(link_score(link) >= 2 for link in queue):
        queue += [Link(urljoin(home.url, path), "") for path in FALLBACK_PATHS]
    while queue and len(pages) < max_pages:
        link = queue.pop(0)
        if link.url in seen:
            continue
        seen.add(link.url)
        try:
            page = web.fetch(link.url)
        except FetchError:
            continue  # e.g. 404, robots.txt or a blocked domain
        if page.url in {fetched.url for fetched in pages}:
            continue  # redirected to a page we already have
        pages.append(page)
        if link_score(link) >= 2:  # a careers page: look for open application links on it
            follow_ups = [found for found in _candidates(page, site) if link_score(found) >= 2]
            queue = follow_ups + queue
    return pages


def _candidates(page: Page, site: str) -> list[Link]:
    """Links worth following: on the same site or in a recruiting system, best first."""
    links = []
    for link in page.links:
        path = urlsplit(link.url).path.lower()
        if path.endswith(FILE_SUFFIXES) or link_score(link) == 0:
            continue
        link_site = _base_domain(link.url)
        if link_site == site or link_site in ATS_SYSTEMS:
            links.append(link)
    return sorted(links, key=link_score, reverse=True)


def _base_domain(url: str) -> str:
    """ "https://careers.example.fi/x" -> "example.fi" (good enough for .fi and .com sites)."""
    host = (urlsplit(url).hostname or "").lower()
    return ".".join(host.split(".")[-2:])


def ats_systems(page: Page) -> list[str]:
    """Recruiting systems seen in the page's code or links."""
    html = page.html.lower()
    return sorted({name for domain, name in ATS_SYSTEMS.items() if domain in html})


# --- 3. decision ---------------------------------------------------------------------


def describe_pages(company: Company, pages: list[Page]) -> str:
    """The material Claude reads: per page its address, emails, relevant links and text."""
    parts = [f"Company: {company.name} (Business ID {company.business_id})"]
    for number, page in enumerate(pages, start=1):
        links = [link for link in page.links if link_score(link) > 0][:LINKS_PER_PAGE]
        link_lines = "\n".join(f"- [{link.text}] {link.url}" for link in links) or "- none"
        parts.append(
            f"=== PAGE {number}: {page.url} ===\n"
            f"Recruiting systems seen in the page code: {', '.join(ats_systems(page)) or 'none'}\n"
            f"Email addresses on the page: {', '.join(sorted(page.emails)) or 'none'}\n"
            f"Relevant links:\n{link_lines}\n"
            f"Text:\n{page.text[:PAGE_TEXT_LIMIT]}"
        )
    return "\n\n".join(parts)


# --- 4. verification -------------------------------------------------------------------


def verify_decision(decision: ChannelDecision, pages: list[Page]) -> str | None:
    """Check Claude's answer against the fetched pages. Returns the problem, or None if OK."""
    needs_evidence = decision.channel_type != "none" or decision.accepts_open_applications == "no"
    if needs_evidence:
        page = next((page for page in pages if page.url == decision.evidence_url), None)
        if page is None:
            return f"the evidence page {decision.evidence_url!r} is not one of the fetched pages"
        if not decision.evidence_quote or not _quote_on_page(decision.evidence_quote, page):
            return "the evidence quote was not found on the page"

    address = (decision.channel_url_or_address or "").strip()
    if decision.channel_type in ("email", "contact_person"):
        emails = set().union(*(page.emails for page in pages))
        if address.lower() not in emails:
            return f"the email address {address!r} does not appear on the fetched pages"
    if decision.channel_type == "contact_person" and not decision.contact_name:
        return "the contact person has no name"
    if decision.channel_type == "ats_form":
        known = {page.url for page in pages} | {link.url for page in pages for link in page.links}
        if _normalize_url(address) not in {_normalize_url(url) for url in known}:
            return f"the form address {address!r} does not appear on the fetched pages"
    return None


def _quote_on_page(quote: str, page: Page) -> bool:
    haystack = _normalize_text(" ".join([page.text, *(link.text for link in page.links)]))
    return _normalize_text(quote) in haystack


def _normalize_text(text: str) -> str:
    """Ignore differences in spacing, letter case and quote or dash characters."""
    for fancy, plain in (("’", "'"), ("‘", "'"), ("“", '"'), ("”", '"'), ("–", "-"), ("—", "-")):
        text = text.replace(fancy, plain)
    return " ".join(text.split()).casefold()


def _normalize_url(url: str) -> str:
    return url.strip().rstrip("/").lower()


# --- saving ------------------------------------------------------------------------------


def _save(session: Session, result: ChannelResult) -> None:
    company = result.company
    company.status = result.status
    company.skip_reason = None if result.status is CompanyStatus.CHANNEL_FOUND else result.reason
    company.channel_type = result.channel_type
    company.channel_url_or_address = result.address
    company.channel_evidence_url = result.evidence_url
    company.channel_evidence_quote = result.evidence_quote
    company.channel_checked_at = utcnow()
    if result.website_found_by_search:
        company.website = result.website
    if result.channel_type is ChannelType.CONTACT_PERSON and result.contact_name:
        # GDPR: only the minimum (name, role, work email, where it was seen)
        session.add(
            Contact(
                company=company,
                name=result.contact_name,
                role=result.contact_role,
                email=result.address,
                source_url=result.evidence_url or "",
            )
        )
    for call in result.calls:
        session.add(
            LLMCall(
                agent=call.agent,
                model=call.model,
                input_tokens=call.input_tokens,
                output_tokens=call.output_tokens,
                company_id=company.id,
            )
        )
    session.add(
        Event(
            agent="channel",
            event="channel_checked",
            company_id=company.id,
            details={
                "status": result.status.value,
                "channel_type": result.channel_type.value,
                "website_found_by_search": result.website_found_by_search,
                "pages": result.pages,
                "web_searches": sum(call.web_searches for call in result.calls),
                "prompt": CHANNEL_PROMPT,
            },
        )
    )
    session.commit()


def purge_contact_data(session: Session) -> tuple[int, int]:
    """GDPR: delete the contact persons and their addresses. The companies stay.

    Returns (contacts deleted, companies whose contact address was cleared).
    """
    contacts = session.scalars(select(Contact)).all()
    companies = session.scalars(
        select(Company).where(Company.channel_type == ChannelType.CONTACT_PERSON)
    ).all()
    for contact in contacts:
        session.delete(contact)
    for company in companies:
        company.channel_url_or_address = None  # a person's work email
        company.channel_evidence_quote = None  # may contain the person's name
    session.add(
        Event(
            agent="cli",
            event="contacts_purged",
            details={"contacts": len(contacts), "companies": len(companies)},
        )
    )
    session.commit()
    return len(contacts), len(companies)
