# Reading the FAQ from a web page.
import pytest

from nephthys.config.store import settings
from nephthys.utils import faq
from nephthys.utils.env import env

PAGE = """<!doctype html><html><head><title>Help</title>
<style>h2 { color: red }</style>
<script>var tracking = "How do I track you?";</script>
<script type="application/ld+json">
{"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
  {"@type": "Question", "name": "Can I get a refund?", "acceptedAnswer": {"@type": "Answer", "text": "<p>Yes, within <b>30 days</b>.</p>"}},
  {"@type": "Question", "name": "How long does shipping take?", "acceptedAnswer": {"@type": "Answer", "text": "duplicate of the visible one"}}
]}
</script></head><body>
<nav><h2>Menu</h2><a href="/">Home</a></nav>
<h1>Frequently asked questions</h1>
<p>Everything you might want to know.</p>
<h2 id="shipping">How long does shipping take? :rocket:</h2>
<p>About two weeks.</p><ul><li>Faster in the US</li><li>Slower elsewhere</li></ul>
<h3><a name="stickers"></a>Do I get stickers?</h3>
<div>Yes &amp; lots of them.</div>
<h2>No anchor here</h2><p>Still an answer.</p>
<h2 id="empty">A heading with nothing under it</h2>
<details id="age"><summary>How old do I need to be?</summary><p>18 or under.</p></details>
<dl><dt id="cost">Is it free?</dt><dd>Completely.</dd></dl>
<footer><h2>Contact</h2><p>mail us</p></footer>
</body></html>"""


def test_web_page_questions_come_from_headings_details_lists_and_search_data():
    entries = {
        e.question: e for e in faq.parse_faq_page(PAGE, "https://example.com/faq#top")
    }
    assert set(entries) == {
        "How long does shipping take?",
        "Do I get stickers?",
        "No anchor here",
        "How old do I need to be?",
        "Is it free?",
        "Can I get a refund?",
    }
    shipping = entries["How long does shipping take?"]
    assert shipping.answer == "About two weeks.\nFaster in the US\nSlower elsewhere"
    assert entries["Do I get stickers?"].answer == "Yes & lots of them."
    assert entries["Can I get a refund?"].answer == "Yes, within 30 days."


def test_web_page_questions_link_to_their_own_anchor_when_there_is_one():
    entries = {
        e.question: e for e in faq.parse_faq_page(PAGE, "https://example.com/faq#top")
    }
    assert (
        entries["How long does shipping take?"].url
        == "https://example.com/faq#shipping"
    )
    assert entries["Do I get stickers?"].url == "https://example.com/faq#stickers"
    assert entries["How old do I need to be?"].url == "https://example.com/faq#age"
    assert entries["Is it free?"].url == "https://example.com/faq#cost"
    assert entries["No anchor here"].url == "https://example.com/faq"
    assert faq.faq_section_url(entries["Is it free?"]) == "https://example.com/faq#cost"


@pytest.mark.parametrize(
    "html",
    [
        "",
        "<p>no questions here</p>",
        "<h2>Only a heading</h2>",
        "<h2>Unclosed <p>text",
        "\x00\xff<<<>>>",
        "<script type='application/ld+json'>{not json</script>",
    ],
)
def test_pages_without_usable_questions_give_nothing_and_never_crash(html):
    assert isinstance(faq.parse_faq_page(html, "https://example.com"), list)


def test_huge_pages_are_capped():
    html = "".join(
        f"<h2 id='q{i}'>Question {i}</h2><p>{'answer ' * 600}</p>" for i in range(400)
    )
    entries = faq.parse_faq_page(html, "https://example.com")
    assert len(entries) == faq.MAX_WEB_ENTRIES
    assert all(len(e.answer) <= faq.MAX_ANSWER_CHARS for e in entries)


def test_canvas_entries_still_link_through_the_faq_link(monkeypatch):
    monkeypatch.setattr(
        settings, "_values", {"msg.faq_link": "https://team.slack.com/docs/T1/F1"}
    )
    entry = faq.FaqEntry(section_id="abc", question="q", answer="a")
    assert (
        faq.faq_section_url(entry)
        == "https://team.slack.com/docs/T1/F1?focus_section_id=abc"
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/faq",
        "http://localhost:3000/admin",
        "http://10.0.0.5/",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/",
        "ftp://example.com/faq",
        "file:///etc/passwd",
    ],
)
async def test_internal_addresses_are_never_fetched(url):
    with pytest.raises(faq.UnsafeUrl):
        await faq._check_public(url)


class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None, chunk=None):
        self.status, self._body, self.headers, self.charset = (
            status,
            body,
            headers or {},
            "utf-8",
        )

        class Content:
            """Like aiohttp's StreamReader: read(n) gives what has arrived so
            far (one network chunk), not everything up to n."""

            position = 0

            async def read(_self, n):
                size = min(n, chunk or len(body))
                data = body[_self.position : _self.position + size]
                _self.position += len(data)
                return data

        self.content = Content()

    def raise_for_status(self):
        if self.status >= 400:
            raise RuntimeError(f"HTTP {self.status}")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeSession:
    def __init__(self, pages):
        self.pages, self.fetched = pages, []

    def get(self, url, **kwargs):
        self.fetched.append(url)
        assert kwargs.get("allow_redirects") is False
        return self.pages[url]


@pytest.fixture()
def web(monkeypatch):
    async def public(url):
        if "internal" in url:
            raise faq.UnsafeUrl("The FAQ page must be on the public internet")

    monkeypatch.setattr(faq, "_check_public", public)
    monkeypatch.setattr(faq, "faq_entries", [])
    monkeypatch.setattr(faq, "_last_refresh_failed", False)

    def use(pages, **values):
        session = FakeSession(pages)
        monkeypatch.setattr(env, "session", session, raising=False)
        monkeypatch.setattr(
            settings, "_values", {"feature.faq_matching": True, **values}
        )
        return session

    return use


async def test_refresh_reads_the_page_and_follows_checked_redirects(web):
    session = web(
        {
            "https://example.com/faq": FakeResponse(
                302, headers={"location": "/help/faq"}
            ),
            "https://example.com/help/faq": FakeResponse(200, PAGE.encode()),
        },
        **{"faq.source_url": "https://example.com/faq"},
    )
    await faq.refresh_faq_entries()
    assert session.fetched == [
        "https://example.com/faq",
        "https://example.com/help/faq",
    ]
    assert len(faq.faq_entries) == 6
    assert faq.last_refresh == {"page": "6 questions"}
    assert {e.url for e in faq.faq_entries} >= {"https://example.com/help/faq#shipping"}


async def test_a_page_that_arrives_in_pieces_is_read_to_the_end(web):
    web(
        {"https://example.com/faq": FakeResponse(200, PAGE.encode(), chunk=64)},
        **{"faq.source_url": "https://example.com/faq"},
    )
    await faq.refresh_faq_entries()
    assert faq.last_refresh == {"page": "6 questions"}


async def test_a_redirect_to_an_internal_address_is_refused(web):
    web(
        {
            "https://example.com/faq": FakeResponse(
                302, headers={"location": "http://internal.service/secrets"}
            )
        },
        **{"faq.source_url": "https://example.com/faq"},
    )
    await faq.refresh_faq_entries()
    assert faq.faq_entries == [] and faq.last_refresh["page"].startswith("failed")


async def test_a_failing_page_keeps_the_last_good_copy(web, monkeypatch):
    web(
        {"https://example.com/faq": FakeResponse(200, PAGE.encode())},
        **{"faq.source_url": "https://example.com/faq"},
    )
    await faq.refresh_faq_entries()
    assert len(faq.faq_entries) == 6
    for broken in (
        FakeResponse(500),
        FakeResponse(200, b"<p>redesigned, no questions</p>"),
        FakeResponse(200, b"x" * (faq.MAX_PAGE_BYTES + 5)),
    ):
        getattr(env.session, "pages")["https://example.com/faq"] = broken
        await faq.refresh_faq_entries()
        assert len(faq.faq_entries) == 6, broken.status
        assert faq.last_refresh["page"].startswith("failed")


async def test_switching_the_faq_off_or_removing_the_source_forgets_it(web):
    web(
        {"https://example.com/faq": FakeResponse(200, PAGE.encode())},
        **{"faq.source_url": "https://example.com/faq"},
    )
    await faq.refresh_faq_entries()
    assert faq.faq_entries
    settings._values["feature.faq_matching"] = False
    await faq.refresh_faq_entries()
    assert faq.faq_entries == []
