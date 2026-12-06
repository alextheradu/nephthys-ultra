import logging
import re
from html.parser import HTMLParser
from typing import NamedTuple

from httpx import HTTPStatusError
from pydantic import BaseModel
from slack_sdk.web.async_client import AsyncWebClient

from nephthys.config.store import settings
from nephthys.utils.ai import ai_client
from nephthys.utils.ai import ChoiceQuestion
from nephthys.utils.ai import decisions
from nephthys.utils.ai import DecisionsResponse
from nephthys.utils.ai import StructuredGuidance
from nephthys.utils.env import env

NO_MATCH = "none"
# "Event name #C123" on one line, or just "#C123" on the line after the name
CHANNEL_LINE = re.compile(r"^(?P<name>.*?)\s*#(?P<id>C[A-Z0-9]+)\s*$")


class FaqEntry(BaseModel):
    """A single question in the FAQ canvas."""

    section_id: str
    question: str
    answer: str
    # Direct link to the question, for entries read from a web page. Canvas
    # entries are linked through the FAQ link setting and their section ID.
    url: str | None = None


class EventChannel(NamedTuple):
    """An event and the channel to ask about it in."""

    name: str
    channel_id: str


class FaqMatch(NamedTuple):
    """What the AI picked for a message: an FAQ entry, or one event's help
    channel, or neither. At most one of the two is set."""

    entry: FaqEntry | None = None
    event: EventChannel | None = None


# Last successfully fetched FAQ, kept if a later refresh fails
faq_entries: list[FaqEntry] = []
# Only send a heartbeat for the first of several failures in a row
_last_refresh_failed = False
_events_entry_missing = False
MIN_EVENTS = 3


_EMOJI = re.compile(r":[a-z0-9_+\-]+:")
_HEADING_TAGS = {"h1", "h2", "h3"}
_BLOCK_TAGS = {"p", "td", "th"}


def _clean(text: str) -> str:
    """Collapse whitespace and drop :emoji: codes."""
    return " ".join(_EMOJI.sub("", text).split())


class _CanvasFaqParser(HTMLParser):
    """Pulls questions and answers out of a canvas's HTML.

    Two layouts are understood, and can be mixed in one canvas:

    - Bullets: each top-level bullet is a question, and the bullets nested
      under it are the answer:
      <ul><li id="...">Question</li><ul><li>Answer</li></ul></ul>
    - Sections: a heading is the question, and the text under it (paragraphs,
      table cells, plain bullets) up to the next heading is the answer. Only
      used for a section that has no bullet questions of its own.
    """

    def __init__(self):
        super().__init__()
        self.entries: list[FaqEntry] = []
        self.ul_depth = 0
        self.li: dict | None = None
        self.question: dict | None = None
        # Section layout
        self.heading: dict | None = None
        self.heading_text: list[str] | None = None
        self.heading_id: str | None = None
        self.block: list[str] | None = None
        self.lines: list[str] = []
        self.section_start = 0

    def handle_starttag(self, tag, attrs):
        if tag in _HEADING_TAGS:
            self._finish_section()
            self.heading_text = []
            self.heading_id = dict(attrs).get("id")
        elif tag == "ul":
            self.ul_depth += 1
        elif tag == "li":
            self.li = {"id": dict(attrs).get("id"), "text": []}
        elif tag in _BLOCK_TAGS and self.block is None and not self.li:
            self.block = []

    def handle_endtag(self, tag):
        if tag in _HEADING_TAGS and self.heading_text is not None:
            text = _clean("".join(self.heading_text))
            self.heading = {"id": self.heading_id, "text": text} if text else None
            self.heading_text = None
        elif tag in _BLOCK_TAGS and self.block is not None:
            text = _clean("".join(self.block))
            if text:
                self.lines.append(text)
            self.block = None
        elif tag == "ul":
            self.ul_depth -= 1
            if self.ul_depth == 0:
                self._finish_question()
        elif tag == "li" and self.li:
            text = " ".join("".join(self.li["text"]).split())
            if self.ul_depth == 1:
                self._finish_question()
                if text and self.li["id"]:
                    self.question = {"id": self.li["id"], "text": text, "answer": []}
            elif self.question and text:
                indent = "  " * (self.ul_depth - 2)
                self.question["answer"].append(f"{indent}- {text}")
            self.li = None

    def handle_data(self, data):
        if self.heading_text is not None:
            self.heading_text.append(data)
        elif self.li:
            self.li["text"].append(data)
        elif self.block is not None:
            self.block.append(data)

    def _finish_question(self):
        if self.question and self.question["answer"]:
            self.entries.append(
                FaqEntry(
                    section_id=self.question["id"],
                    question=self.question["text"],
                    answer="\n".join(self.question["answer"]),
                )
            )
        elif self.question:
            # A bullet with nothing under it is just text in the section
            self.lines.append(_clean(self.question["text"]))
        self.question = None

    def _finish_section(self):
        """Turn the section that just ended into an entry, unless it already
        has bullet questions."""
        heading = self.heading
        if heading and heading["id"] and len(self.entries) == self.section_start:
            lines = [
                line
                for line in self.lines
                if not line.lower().startswith("back to table of contents")
            ]
            answer = "\n".join(lines)
            if answer and "table of contents" not in heading["text"].lower():
                self.entries.append(
                    FaqEntry(
                        section_id=heading["id"],
                        question=heading["text"],
                        answer=answer,
                    )
                )
        self.lines = []
        self.section_start = len(self.entries)
        self.heading = None


def parse_faq_canvas(html: str) -> list[FaqEntry]:
    """Parse FAQ entries from canvas HTML. If a question appears more than
    once, the last copy wins."""
    parser = _CanvasFaqParser()
    parser.feed(html)
    parser.close()
    parser._finish_section()

    def key(question: str) -> str:
        return re.sub(r"[\u2018\u2019]", "'", question).lower()

    deduped = {key(entry.question): entry for entry in parser.entries}
    return list(deduped.values())


_SKIPPED_TAGS = {
    "script",
    "style",
    "nav",
    "header",
    "footer",
    "noscript",
    "svg",
    "form",
    "aside",
}
_WEB_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_LINE_TAGS = {"p", "li", "td", "th", "dd", "div", "br", "tr", "pre", "blockquote"}
MAX_PAGE_BYTES = 2 * 1024 * 1024
MAX_WEB_ENTRIES = 200
MAX_ANSWER_CHARS = 1500


class _WebFaqParser(HTMLParser):
    """Pulls questions and answers out of an ordinary web page.

    Understood, in any mix:
    - a heading, with the text under it up to the next heading as the answer;
    - <details><summary>Question</summary>Answer</details>;
    - <dt>Question</dt><dd>Answer</dd>;
    - FAQ data for search engines (JSON-LD of type FAQPage).

    A question links to its own anchor when the page gives it an id."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.entries: list[
            tuple[str | None, str, str]
        ] = []  # (anchor, question, answer)
        self.json_ld: list[str] = []
        self._skip = 0
        self._in_json_ld = False
        self._question: list[str] | None = None  # collecting question text
        self._question_tag = ""
        self._anchor: str | None = None
        self._current: tuple[str | None, str] | None = None
        self._answer: list[str] = []
        self._line: list[str] = []
        self._details_id: str | None = None

    # -- helpers
    def _end_line(self):
        text = _clean("".join(self._line))
        if text:
            self._answer.append(text)
        self._line = []

    def _finish(self):
        self._end_line()
        if self._current:
            anchor, question = self._current
            answer = "\n".join(self._answer)[:MAX_ANSWER_CHARS]
            if question and answer:
                self.entries.append((anchor, question, answer))
        self._current = None
        self._answer = []

    # -- parser events
    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "script" and "ld+json" in (attributes.get("type") or ""):
            self._in_json_ld = True
            self.json_ld.append("")
            return
        if tag in _SKIPPED_TAGS:
            self._skip += 1
            return
        if self._skip:
            return
        if tag in _WEB_HEADINGS or tag in ("summary", "dt"):
            self._finish()
            self._question = []
            self._question_tag = tag
            self._anchor = attributes.get("id")
        elif self._question is not None and tag == "a" and not self._anchor:
            # <h2><a id="shipping"></a>Shipping</h2>
            self._anchor = attributes.get("id") or attributes.get("name")
        elif tag == "details":
            self._finish()
            self._details_id = attributes.get("id")
        elif tag in _LINE_TAGS:
            self._end_line()

    def handle_endtag(self, tag):
        if tag == "script" and self._in_json_ld:
            self._in_json_ld = False
            return
        if tag in _SKIPPED_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if self._question is not None and tag == self._question_tag:
            question = _clean("".join(self._question))[:300]
            anchor = self._anchor or (self._details_id if tag == "summary" else None)
            # The page's main title is not a question, just where the page starts
            self._current = (anchor, question) if question and tag != "h1" else None
            self._question = None
            self._answer, self._line = [], []
        elif tag == "details":
            self._finish()
            self._details_id = None
        elif tag in _LINE_TAGS:
            self._end_line()

    def handle_data(self, data):
        if self._in_json_ld:
            self.json_ld[-1] += data
        elif self._skip:
            return
        elif self._question is not None:
            self._question.append(data)
        elif self._current:
            self._line.append(data)


def _json_ld_entries(blocks: list[str]) -> list[tuple[str | None, str, str]]:
    """Questions from schema.org FAQPage data, as (anchor, question, answer)."""
    import json

    found: list[tuple[str | None, str, str]] = []

    def strip_tags(text: str) -> str:
        text = _clean(re.sub(r"<[^>]+>", " ", text))
        return re.sub(r"\s+([.,!?;:])", r"\1", text)

    def walk(node):
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            kind = node.get("@type")
            kinds = kind if isinstance(kind, list) else [kind]
            if "Question" in kinds:
                answer = node.get("acceptedAnswer") or {}
                if isinstance(answer, list):
                    answer = answer[0] if answer else {}
                question = strip_tags(str(node.get("name") or ""))[:300]
                text = (
                    strip_tags(str(answer.get("text") or ""))
                    if isinstance(answer, dict)
                    else ""
                )
                if question and text:
                    found.append((None, question, text[:MAX_ANSWER_CHARS]))
            for value in node.values():
                if isinstance(value, (dict, list)):
                    walk(value)

    for block in blocks:
        try:
            walk(json.loads(block))
        except ValueError:
            continue
    return found


def parse_faq_page(html: str, page_url: str) -> list[FaqEntry]:
    """Parse FAQ entries from a web page. `page_url` is where it was fetched
    from, and what entries without their own anchor link to."""
    parser = _WebFaqParser()
    parser.feed(html)
    parser.close()
    parser._finish()
    base = page_url.split("#")[0]

    found = parser.entries
    known = {question.lower() for _anchor, question, _answer in found}
    # FAQ data for search engines fills in whatever the visible page did not give
    found += [e for e in _json_ld_entries(parser.json_ld) if e[1].lower() not in known]

    entries: dict[str, FaqEntry] = {}
    for anchor, question, answer in found[:MAX_WEB_ENTRIES]:
        entries[question.lower()] = FaqEntry(
            section_id=anchor or "",
            question=question,
            answer=answer,
            url=f"{base}#{anchor}" if anchor else base,
        )
    return list(entries.values())


class UnsafeUrl(Exception):
    """The address points somewhere the bot should not fetch from."""


async def _check_public(url: str) -> None:
    """Refuse addresses on this machine or a private network. The FAQ page is
    fetched by the server, so it must not be usable to reach internal services."""
    import asyncio
    import ipaddress
    from urllib.parse import urlparse

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise UnsafeUrl("The FAQ page must be an http(s) address")
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(parsed.hostname, None)
    except OSError:
        raise UnsafeUrl(f"Could not find {parsed.hostname}")
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            raise UnsafeUrl("The FAQ page must be on the public internet")


async def fetch_faq_page(url: str) -> list[FaqEntry]:
    """Download a web page and read FAQ entries from it."""
    from aiohttp import ClientTimeout
    from urllib.parse import urljoin

    for _ in range(4):  # follow a few redirects, checking each hop
        await _check_public(url)
        async with env.session.get(
            url,
            timeout=ClientTimeout(total=15),
            allow_redirects=False,
            headers={"User-Agent": "Nephthys FAQ reader", "Accept": "text/html"},
        ) as res:
            if res.status in (301, 302, 303, 307, 308) and res.headers.get("location"):
                url = urljoin(url, res.headers["location"])
                continue
            res.raise_for_status()
            # read(n) returns as soon as any data has arrived, so one call
            # gives only the first network chunk of the page: keep reading
            # until the end.
            body = bytearray()
            while chunk := await res.content.read(MAX_PAGE_BYTES + 1 - len(body)):
                body += chunk
                if len(body) > MAX_PAGE_BYTES:
                    raise ValueError("The FAQ page is too large (over 2 MB)")
            html = body.decode(res.charset or "utf-8", errors="replace")
            return parse_faq_page(html, url)
    raise ValueError("The FAQ page redirects too many times")


async def fetch_faq_canvas(canvas_id: str) -> list[FaqEntry]:
    info = await AsyncWebClient(token=env.slack_user_token).files_info(file=canvas_id)
    file: dict = info["file"]  # type: ignore (assuming file exists)
    url = file.get("url_private_download") or file["url_private"]
    async with env.session.get(
        url, headers={"Authorization": f"Bearer {env.slack_user_token}"}
    ) as res:
        res.raise_for_status()
        html = await res.text()
    return parse_faq_canvas(html)


# What the last refresh found per source, for the "check" button in the web UI
last_refresh: dict[str, str] = {}


async def refresh_faq_entries() -> None:
    """Re-read the FAQ from its canvas and/or web page. A source that fails
    keeps the entries it gave last time."""
    global faq_entries, _last_refresh_failed, _events_entry_missing
    canvas_id = env.transcript.faq_canvas_id
    page_url = env.transcript.faq_source_url
    last_refresh.clear()
    if not canvas_id and not page_url:
        faq_entries = []
        return

    merged: dict[str, FaqEntry] = {}
    failed = False
    for name, source, fetch in (
        ("canvas", canvas_id, fetch_faq_canvas),
        ("page", page_url, fetch_faq_page),
    ):
        if not source:
            continue
        is_page = name == "page"
        try:
            entries = await fetch(source)
            if not entries:
                raise ValueError("no questions were found in it")
            last_refresh[name] = f"{len(entries)} questions"
        except Exception as e:
            failed = True
            last_refresh[name] = f"failed: {e}"
            if not _last_refresh_failed:
                logging.error(f"Could not read the FAQ {name} ({source}): {e}")
            # keep what this source gave last time
            entries = [x for x in faq_entries if bool(x.url) == is_page]
        for entry in entries:
            merged[entry.question.lower()] = entry
    _last_refresh_failed = failed
    faq_entries = list(merged.values())

    missing = bool(env.transcript.faq_events_question) and events_entry() is None
    if missing and not _events_entry_missing:
        logging.warning(
            f"No FAQ entry matches faq_events_question={env.transcript.faq_events_question!r} "
            f"and none looks like an event list, headings={[e.question for e in faq_entries]}"
        )
    _events_entry_missing = missing
    logging.info(f"Loaded {len(faq_entries)} FAQ entries ({last_refresh})")


def faq_link_label(entry: FaqEntry) -> str:
    """The question, escaped for use inside a Slack <url|label> link."""
    return (
        entry.question.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )


def faq_section_url(entry: FaqEntry) -> str:
    """Deep link to a single question, on its web page or in the FAQ canvas."""
    if entry.url:
        return entry.url
    return f"{env.transcript.faq_link}?focus_section_id={entry.section_id}"


def parse_event_channels(answer: str) -> list[EventChannel]:
    """Read an "event, then its help channel" list out of an FAQ answer."""
    events: dict[str, EventChannel] = {}
    previous = ""
    for line in answer.splitlines():
        line = line.strip()
        match = CHANNEL_LINE.match(line)
        if not match:
            previous = line
            continue
        name = match["name"] or previous
        if name and match["id"] != env.slack_help_channel:
            events.setdefault(name.lower(), EventChannel(name, match["id"]))
        previous = ""
    return list(events.values())


def events_entry() -> FaqEntry | None:
    question = env.transcript.faq_events_question
    if not question:
        return None
    prefix = question.lower()
    entry = next(
        (e for e in faq_entries if e.question.lower().startswith(prefix)), None
    )
    if entry:
        return entry
    best = max(
        faq_entries, key=lambda e: len(parse_event_channels(e.answer)), default=None
    )
    if best and len(parse_event_channels(best.answer)) >= MIN_EVENTS:
        return best
    return None


def event_channels() -> list[EventChannel]:
    """The events listed in this program's FAQ canvas, or none if the program
    doesn't have such a list (the transcript's `faq_events_question`)."""
    entry = events_entry()
    return parse_event_channels(entry.answer) if entry else []


def event_suggestion(event: EventChannel) -> str:
    """The reply pointing someone to an event's help channel."""
    name = event.name.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return env.transcript.event_channel_suggestion.replace("{program}", name).replace(
        "{channel}", f"<#{event.channel_id}>"
    )


def _confident_choice[T](
    response: DecisionsResponse,
    key: str,
    options: dict[str, T],
    text: str,
    require_confidence: bool = False,
) -> T | None:
    """The option the AI picked for `key`, unless it said none or wasn't confident."""
    answer = response["answers"].get(key)
    if not answer or answer["type"] != "choice":
        logging.error(
            f'AI response is missing {key} answer for text="{text}" response="{response}"'
        )
        return None
    choice = answer["choice"]
    confidence = answer.get("confidence")
    if confidence is None:
        confidence = answer.get("probabilities", {}).get(choice)
    if confidence is None and not require_confidence:
        logging.warning(
            f"{key} match has no confidence, using it anyway choice={choice!r}"
        )
    logging.info(f"{key} match choice={choice!r} confidence={confidence}")
    if choice == NO_MATCH:
        return None
    if confidence is None and require_confidence:
        return None
    if confidence is not None and confidence < env.ai_faq_min_confidence:
        return None
    return options.get(choice)


async def match_faq(text: str, not_identity_verified: bool = False) -> FaqMatch:
    """Ask the AI which FAQ entry (if any) answers the given message, and which
    event's help channel (if any) it is about.

    The model only picks from the transcript's FAQ entries and event list, so it
    can't make up an answer. `not_identity_verified` tells it the sender hasn't
    been identity verified. Only one of the entry and the
    event is returned: a specific FAQ entry wins, but the event's own channel
    beats the generic "support for events" entry. Returns an empty match if
    nothing is confident enough."""
    entries = faq_entries
    if not entries or not ai_client or not text.strip():
        return FaqMatch()

    program = env.transcript.program_name
    criteria: dict[str, StructuredGuidance | None] = {
        entry.question: entry.answer for entry in entries
    }
    criteria[NO_MATCH] = (
        "None of the FAQ entries clearly answer this message, "
        "or the message is about a personal/account-specific issue that needs a human."
    )

    state: dict = {"message": {"message_content": text}}
    instructions = f"A participant in {program} sent this support message. Which FAQ entry directly answers their question?"
    if settings.get("prompt.faq_extra"):
        instructions += " " + settings.get("prompt.faq_extra")
    if not_identity_verified:
        state["user"] = {"identity_verified": False}
        instructions += (
            " The sender has not been identity verified; take that into account "
            "where the right answer depends on it."
        )

    questions: dict[str, ChoiceQuestion] = {
        "faq": {"type": "choice", "instructions": instructions, "criteria": criteria}
    }
    events = event_channels()
    if events:
        event_criteria: dict[str, StructuredGuidance | None] = {
            event.name: f"The message is about {event.name}." for event in events
        }
        event_criteria[NO_MATCH] = (
            "The message is a general question, is about several events, "
            "or it is not clear which one it is about."
        )
        questions["event"] = {
            "type": "choice",
            "instructions": (
                f"A participant in {program} sent this support message. If it is "
                "clearly about one specific event or program (named, or an obvious "
                "reference to it), choose that event so they can be pointed to its "
                "own help channel."
            ),
            "criteria": event_criteria,
        }

    model = env.ai_faq_model
    try:
        response = await decisions(model=model, state=state, questions=questions)
    except HTTPStatusError as e:
        logging.error(
            f'Failed to match FAQ text="{text}" error="{e}" response="{e.response.text}"'
        )
        return FaqMatch()
    except Exception as e:
        logging.error(f'Failed to match FAQ text="{text}" error="{e}"', exc_info=True)
        return FaqMatch()

    entry = _confident_choice(
        response, "faq", {entry.question: entry for entry in entries}, text
    )
    event = (
        _confident_choice(
            response,
            "event",
            {event.name: event for event in events},
            text,
            require_confidence=True,
        )
        if events
        else None
    )
    if event and (entry is None or entry is events_entry()):
        return FaqMatch(event=event)
    return FaqMatch(entry=entry)
