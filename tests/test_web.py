import pytest
from fakes import FakeWeb

from hakemusagentti.integrations import web as web_module
from hakemusagentti.integrations.web import FetchError, parse_page

SITE = "https://www.esimerkki.fi"
HOME = """<html><head><title>Esimerkki Oy</title></head><body>
<nav><a href="/ura">Ura</a> <a href="yhteystiedot#kartta">Yhteystiedot</a>
<a href="mailto:Info@Esimerkki.fi?subject=Hei">Sähköposti</a></nav>
<script>var x = "piilo@esimerkki.fi";</script>
<p>Esimerkki Oy tekee ohjelmistoja.</p>
<footer>Esimerkki Oy, Y-tunnus 1234567-8</footer></body></html>"""


def cloudflare_encode(email: str, key: int = 0x42) -> str:
    return f"{key:02x}" + "".join(f"{ord(char) ^ key:02x}" for char in email)


# --- reading a page -----------------------------------------------------------------


def test_parse_page_reads_links_emails_and_business_ids():
    page = parse_page(f"{SITE}/", HOME)
    urls = [link.url for link in page.links]
    assert f"{SITE}/ura" in urls  # relative links become absolute
    assert f"{SITE}/yhteystiedot" in urls  # without the #fragment
    assert page.emails == {"info@esimerkki.fi"}  # scripts are ignored, case is normalized
    assert page.business_ids == {"1234567-8"}
    assert "tekee ohjelmistoja" in page.text


def test_hidden_and_written_out_email_addresses_are_found():
    html = f"""<html><body>
    <p>Rekrytointi: rekry(at)esimerkki.fi ja hr [at] esimerkki [dot] fi</p>
    <span class="__cf_email__" data-cfemail="{cloudflare_encode("ura@esimerkki.fi")}">[email]</span>
    <img src="logo@2x.png"> logo@2x.png
    </body></html>"""
    assert parse_page(SITE, html).emails == {
        "rekry@esimerkki.fi",
        "hr@esimerkki.fi",
        "ura@esimerkki.fi",
    }


def test_broken_html_gives_an_empty_page_instead_of_crashing():
    assert parse_page(SITE, "").text == ""


# --- polite fetching ------------------------------------------------------------------


def test_fetch_returns_the_page():
    site = FakeWeb({f"{SITE}/": HOME})
    page = site.fetcher().fetch(f"{SITE}/")
    assert page.url == f"{SITE}/"
    assert page.business_ids == {"1234567-8"}
    assert site.requests == [f"{SITE}/robots.txt", f"{SITE}/"]  # robots.txt first


def test_robots_txt_is_respected():
    site = FakeWeb(
        {f"{SITE}/": HOME, f"{SITE}/ura": "<p>Ura</p>"},
        robots={SITE: "User-agent: *\nDisallow: /ura\n"},
    )
    fetcher = site.fetcher()
    fetcher.fetch(f"{SITE}/")
    with pytest.raises(FetchError, match="robots.txt"):
        fetcher.fetch(f"{SITE}/ura")
    assert f"{SITE}/ura" not in site.requests  # not even requested


def test_robots_txt_rules_for_our_own_user_agent():
    robots = "User-agent: Hakemusagentti\nDisallow: /\n\nUser-agent: *\nDisallow:\n"
    site = FakeWeb({f"{SITE}/": HOME}, robots={SITE: robots})
    with pytest.raises(FetchError, match="robots.txt"):
        site.fetcher().fetch(f"{SITE}/")


def test_robots_txt_server_error_means_nothing_may_be_fetched():
    site = FakeWeb({f"{SITE}/": HOME}, robots={SITE: 503})
    with pytest.raises(FetchError, match="robots.txt"):
        site.fetcher().fetch(f"{SITE}/")


def test_blocked_domain_is_never_requested():
    site = FakeWeb()
    with pytest.raises(FetchError, match="blocked domain"):
        site.fetcher().fetch("https://www.linkedin.com/company/esimerkki")
    assert site.requests == []


def test_redirects_are_followed_but_not_to_blocked_domains():
    site = FakeWeb(
        {
            "http://esimerkki.fi/": (301, "", {"location": f"{SITE}/"}),
            f"{SITE}/": HOME,
            f"{SITE}/some": (302, "", {"location": "https://www.linkedin.com/x"}),
        }
    )
    fetcher = site.fetcher()
    assert fetcher.fetch("http://esimerkki.fi/").url == f"{SITE}/"  # the final address
    with pytest.raises(FetchError, match="blocked domain"):
        fetcher.fetch(f"{SITE}/some")
    assert not any("linkedin" in url for url in site.requests)


def test_pause_between_requests_to_the_same_host(monkeypatch):
    sleeps = []
    monkeypatch.setattr(web_module.time, "sleep", sleeps.append)
    site = FakeWeb({f"{SITE}/": HOME, f"{SITE}/ura": "<p>Ura</p>"})
    fetcher = site.fetcher(delay_seconds=1.0)
    fetcher.fetch(f"{SITE}/")
    fetcher.fetch(f"{SITE}/ura")
    assert len(sleeps) == 2  # before the home page (after robots.txt) and before /ura
    assert all(0.9 < seconds <= 1.0 for seconds in sleeps)


def test_crawl_delay_in_robots_txt_is_honoured(monkeypatch):
    sleeps = []
    monkeypatch.setattr(web_module.time, "sleep", sleeps.append)
    site = FakeWeb({f"{SITE}/": HOME}, robots={SITE: "User-agent: *\nCrawl-delay: 5\n"})
    site.fetcher(delay_seconds=1.0).fetch(f"{SITE}/")
    assert 4.9 < sleeps[0] <= 5.0


def test_site_asking_for_a_very_long_pause_is_skipped():
    site = FakeWeb({f"{SITE}/": HOME}, robots={SITE: "User-agent: *\nCrawl-delay: 120\n"})
    with pytest.raises(FetchError, match="pause"):
        site.fetcher().fetch(f"{SITE}/")


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        ((404, "Not found", {"content-type": "text/html"}), "HTTP 404"),
        ((200, "%PDF-1.7", {"content-type": "application/pdf"}), "not an HTML page"),
    ],
)
def test_errors_and_non_html_pages(answer, message):
    site = FakeWeb({f"{SITE}/x": answer})
    with pytest.raises(FetchError, match=message):
        site.fetcher().fetch(f"{SITE}/x")
