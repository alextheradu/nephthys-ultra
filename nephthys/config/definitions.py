# Every setting the bot has. The defaults here are the one generic template
# that ships with the code: they name no program and contain no workspace IDs.
from typing import Any
from zoneinfo import available_timezones

from nephthys.config.registry import add_section
from nephthys.config.registry import register
from nephthys.config.registry import Section
from nephthys.config.registry import SettingDef
from nephthys.config.registry import SettingError

_section = ""


def section(id: str, title: str, description: str = "", **kwargs: Any) -> None:
    global _section
    add_section(Section(id=id, title=title, description=description, **kwargs))
    _section = id


def s(key: str, type: str, default: Any, label: str, help: str = "", **kwargs: Any):
    register(
        SettingDef(
            key=key,
            type=type,
            default=default,
            section=_section,
            label=label,
            help=help,
            **kwargs,
        )
    )


def msg(name: str, default: str, label: str, help: str = "", **kwargs: Any):
    """A message setting. `name` is also the attribute on `env.transcript`."""
    s(f"msg.{name}", "message", default, label, help, **kwargs)


def _timezone(value: str) -> None:
    if value not in available_timezones():
        raise SettingError("Not a known timezone (for example Europe/London)")


def _http_url(value: str) -> None:
    if value and not value.startswith(("https://", "http://")):
        raise SettingError("Must be a full http(s):// URL")


LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")

# ---------------------------------------------------------------------------
# Internal state (never shown as a form)
# ---------------------------------------------------------------------------
section("system", "System", hidden=True, export_group="none")
s("setup.complete", "bool", False, "Setup finished")
s(
    "system.base_url",
    "url",
    "",
    "Public URL",
    "Where this instance is reachable. Set during setup.",
    env_vars=("BASE_URL", "COOLIFY_URL"),
    attr="base_url",
)
s("system.setup_user", "user", "", "Who ran setup")
s("system.slack_app_id", "str", "", "Slack app ID")
s("system.manifest_hash", "str", "", "Hash of the manifest the Slack app was given")
s(
    "system.backfill_at",
    "str",
    "",
    "When past tickets were last imported from Slack",
)
s("system.backfill_version", "int", 0, "Which import rules last ran to the end")
s("system.seeded_macros", "bool", False, "Default macros were created")
s("system.mcp_token_hash", "str", "", "Hash of the debug access token")
s(
    "system.logo_version",
    "str",
    "",
    "Version of the uploaded logo",
    "Empty when there is no logo. Changes on every upload so caches refresh.",
)

# ---------------------------------------------------------------------------
# Slack app
# ---------------------------------------------------------------------------
section(
    "slack",
    "Slack app",
    "Credentials of the Slack app this bot runs as.",
    page="slack",
    export_group="credentials",
)
s(
    "slack.bot_token",
    "secret",
    "",
    "Bot token",
    "Starts with xoxb-. From OAuth & Permissions.",
    env_vars=("SLACK_BOT_TOKEN",),
    attr="slack_bot_token",
)
s(
    "slack.user_token",
    "secret",
    "",
    "User token",
    "Starts with xoxp-. Used for search, canvases and deleting messages. "
    "A workspace admin's token unlocks deletion without Prometheus.",
    env_vars=("SLACK_USER_TOKEN",),
    attr="slack_user_token",
)
s(
    "slack.signing_secret",
    "secret",
    "",
    "Signing secret",
    "From Basic Information. Used to check that requests really come from Slack.",
    env_vars=("SLACK_SIGNING_SECRET",),
    attr="slack_signing_secret",
)
s(
    "slack.client_id",
    "str",
    "",
    "Client ID",
    "From Basic Information. Needed for Sign in with Slack.",
)
s(
    "slack.client_secret",
    "secret",
    "",
    "Client secret",
    "From Basic Information. Needed for Sign in with Slack.",
)
s(
    "slack.socket_mode",
    "bool",
    False,
    "Socket mode",
    "Connect out to Slack instead of receiving requests. Passthrough does not work in socket mode.",
)
s(
    "slack.app_token",
    "secret",
    "",
    "App-level token",
    "Starts with xapp-. Only needed for socket mode.",
    env_vars=("SLACK_APP_TOKEN",),
    depends_on="slack.socket_mode",
)
s(
    "slack.config_refresh_token",
    "secret",
    "",
    "App configuration refresh token",
    "Lets Nephthys update the Slack app's manifest by itself. Optional.",
)
s(
    "slack.extra_manifest",
    "json",
    {},
    "Extra manifest",
    "JSON merged into the generated manifest: your own scopes, slash commands, events and shortcuts.",
)
s(
    "slack.workspace_url",
    "url",
    "",
    "Workspace URL",
    "For example https://yourteam.slack.com. Used for links to messages. Filled in automatically.",
)

# ---------------------------------------------------------------------------
# Channels and people
# ---------------------------------------------------------------------------
section(
    "channels",
    "Channels and people",
    "Where the bot works and who looks after it.",
    page="channels",
    export_group="channels",
)
s(
    "channels.help",
    "channel",
    "",
    "Help channel",
    "The public channel where people ask questions.",
    env_vars=("SLACK_HELP_CHANNEL",),
    attr="slack_help_channel",
)
s(
    "channels.tickets",
    "channel",
    "",
    "Tickets channel",
    "A private channel where each open question is tracked.",
    env_vars=("SLACK_TICKET_CHANNEL",),
    attr="slack_ticket_channel",
)
s(
    "channels.team",
    "channel",
    "",
    "Team channel",
    "The support team's channel. Its members are helpers and can use this web UI.",
    env_vars=("SLACK_BTS_CHANNEL",),
    attr="slack_bts_channel",
)
s(
    "channels.heartbeat",
    "channel",
    "",
    "Heartbeat channel",
    "Where the bot posts that it is online, and warnings and errors. Optional.",
    env_vars=("SLACK_HEARTBEAT_CHANNEL",),
    attr="slack_heartbeat_channel",
)
s(
    "channels.identity",
    "channel",
    "",
    "Identity help channel",
    "Used by the {identity_channel} placeholder. Optional.",
)
s(
    "people.maintainer",
    "user",
    "",
    "Maintainer",
    "Mentioned when something goes wrong. Used by the {owner} placeholder.",
    env_vars=("SLACK_MAINTAINER_ID",),
    attr="slack_maintainer_id",
)

# ---------------------------------------------------------------------------
# General
# ---------------------------------------------------------------------------
section("general", "General", "Names shown to people.", export_group="features")
s(
    "general.program_name",
    "str",
    "Support",
    "Program name",
    "What this help channel is for. Used in messages and by the AI.",
    env_vars=("PROGRAM",),
)
s(
    "general.app_title",
    "str",
    "Nephthys",
    "App title",
    "Shown at the top of the App Home and of this site.",
    env_vars=("APP_TITLE",),
    attr="app_title",
)
s(
    "general.logo_on_messages",
    "bool",
    True,
    "Use the logo on the bot's Slack messages",
    "Once a logo is uploaded above, the bot's messages show it as their picture.",
)
s(
    "permissions.tag_editors",
    "choice",
    "helpers",
    "Who can create and edit tags",
    choices=("admins", "helpers"),
)
s(
    "bot.paused",
    "bool",
    False,
    "Pause the bot",
    "While paused the bot ignores new messages in the help channel. Buttons on existing tickets still work.",
)

# ---------------------------------------------------------------------------
# Features
# ---------------------------------------------------------------------------
section(
    "tickets",
    "Tickets",
    "What happens when someone asks a question.",
    page="features",
)
s(
    "feature.first_time_welcome",
    "bool",
    True,
    "Separate welcome for first-time posters",
    "Off: everyone gets the normal new-ticket message.",
)
s(
    "feature.wait_time",
    "bool",
    True,
    "Show the typical wait",
    "Adds a line under the welcome with the average time to a first reply.",
)
s(
    "feature.wait_time_days",
    "int",
    7,
    "Days of history used for the typical wait",
    minimum=1,
    maximum=90,
    depends_on="feature.wait_time",
)
s(
    "feature.broadcast_delete",
    "bool",
    True,
    "Remove thread replies also sent to the channel",
    "Deletes the channel copy and asks the poster to keep to the thread.",
)
s(
    "feature.delete_cleanup",
    "bool",
    True,
    "Tidy up after deleted questions",
    "When someone deletes their question and nobody but the bot has answered, "
    "the bot's replies and the ticket are deleted too. Importing past tickets "
    "does the same for questions deleted earlier.",
)
s(
    "feature.feedback",
    "bool",
    False,
    "Ask for feedback after resolving",
    "The poster can rate how well their question was answered.",
    env_vars=("ENABLE_FEEDBACK",),
    attr="enable_feedback",
)
s(
    "feature.credit_non_helpers",
    "bool",
    True,
    "Credit non-helpers for resolved tickets",
    "Off: only helpers can be credited.",
    env_vars=("CREDIT_NON_HELPERS",),
    attr="credit_non_helpers",
)
s(
    "feature.shortcuts",
    "bool",
    True,
    "Message shortcuts",
    "Helpers can edit or delete the bot's messages from the message menu in Slack.",
)

section(
    "stale", "Stale tickets", "Closing tickets nobody has touched.", page="features"
)
s(
    "feature.stale_autoclose",
    "bool",
    False,
    "Close inactive tickets automatically",
    "Not recommended for most channels: it hides unanswered questions.",
)
s(
    "stale.days",
    "int",
    7,
    "Days of inactivity before closing",
    minimum=1,
    maximum=365,
    env_vars=("STALE_TICKET_DAYS",),
    depends_on="feature.stale_autoclose",
)

section(
    "summary", "Daily summary", "A daily post in the team channel.", page="features"
)
s(
    "feature.daily_summary",
    "bool",
    True,
    "Post a daily summary",
    env_vars=("DAILY_SUMMARY",),
    attr="daily_summary",
)
s(
    "summary.hour",
    "int",
    0,
    "Hour to post (0-23)",
    minimum=0,
    maximum=23,
    depends_on="feature.daily_summary",
)
s(
    "summary.timezone",
    "str",
    "Europe/London",
    "Timezone",
    "Used for the daily summary and for what counts as today.",
    validate=_timezone,
)
s(
    "summary.max_tickets",
    "int",
    50,
    "Most open tickets to list",
    minimum=0,
    maximum=500,
    env_vars=("DAILY_SUMMARY_MAX_TICKETS",),
    attr="daily_summary_max_tickets",
    depends_on="feature.daily_summary",
)

section(
    "faq",
    "FAQ",
    "Linking people to answers that already exist. The FAQ can be a Slack "
    "canvas, a page on a website, or both.",
    page="features",
)
s(
    "feature.faq_matching",
    "bool",
    True,
    "Link the matching FAQ entry on new tickets",
    "Needs an FAQ canvas or web page below, and an AI key.",
)
s(
    "faq.canvas_id",
    "str",
    "",
    "FAQ canvas ID",
    "The F... ID of a Slack canvas. Each top-level bullet is a question. Needs a user token.",
    depends_on="feature.faq_matching",
)
s(
    "faq.source_url",
    "url",
    "",
    "FAQ web page",
    "Address of a public FAQ page. Questions are read from its headings, its "
    "expandable sections, or its FAQ data for search engines, and people are "
    "linked straight to the matching question. The page must work without "
    "JavaScript; use the check below to see what was found.",
    depends_on="feature.faq_matching",
)
s(
    "faq.min_confidence",
    "float",
    0.6,
    "How sure the AI must be (0-1)",
    minimum=0,
    maximum=1,
    env_vars=("AI_FAQ_MIN_CONFIDENCE",),
    attr="ai_faq_min_confidence",
    depends_on="feature.faq_matching",
)
s(
    "faq.refresh_minutes",
    "int",
    15,
    "Minutes between re-reading the canvas",
    minimum=1,
    maximum=1440,
    depends_on="feature.faq_matching",
)
s(
    "feature.event_suggestion",
    "bool",
    False,
    "Point people to a specific event's help channel",
    "Needs the question below.",
)
s(
    "faq.events_question",
    "str",
    "",
    "FAQ question that lists events and their help channels",
    depends_on="feature.event_suggestion",
)

section("ai_features", "AI features", "Each needs an AI key.", page="features")
s("feature.ai_titles", "bool", True, "Write a short title for each ticket")
s(
    "feature.ai_category_tagging",
    "bool",
    True,
    "Pick a category tag for each ticket",
    env_vars=("AI_CATEGORY_TAGGING",),
    attr="ai_category_tagging",
)
s(
    "feature.ask_ai",
    "bool",
    True,
    'Show the "ask ai" button',
    "The bot searches Slack and replies with a cited answer.",
)
s(
    "ai.help_min_tickets",
    "int",
    4,
    "Show it to people with more than this many past tickets",
    "0 shows it from a person's second ticket onwards.",
    minimum=0,
    maximum=10000,
    depends_on="feature.ask_ai",
)
s(
    "feature.stale_ai_check",
    "bool",
    True,
    "Let the AI decide whether a stale ticket should really close",
)

section(
    "web", "Web and API", "What this site offers besides settings.", page="features"
)
s(
    "feature.public_api",
    "bool",
    True,
    "Stats API",
    "The /api endpoints. Ticket text always needs an API key.",
)
s(
    "feature.lobby",
    "bool",
    True,
    "Lobby and API keys",
    "Any member of the workspace can sign in and create API keys.",
)
s(
    "feature.mcp",
    "bool",
    False,
    "Debug access for AI tools (MCP)",
    "Lets an AI assistant such as Claude Code read this instance's status, logs "
    "and settings (never secrets) to help debug it. Needs a token from the Status page.",
)
s(
    "feature.mcp_write",
    "bool",
    False,
    "Let AI tools change settings",
    "Anyone holding the debug access token can then change and reset settings "
    "(never secrets), not just read them. Changes show in History as 'mcp'.",
    depends_on="feature.mcp",
)
s(
    "feature.heartbeat",
    "bool",
    True,
    "Post warnings and errors to the heartbeat channel",
)

# ---------------------------------------------------------------------------
# AI
# ---------------------------------------------------------------------------
section(
    "ai",
    "AI provider",
    "Any OpenAI-compatible API. It must not train on your prompts.",
    page="ai",
    export_group="ai",
)
s(
    "ai.base_url",
    "url",
    "https://ai.hackclub.com/proxy/v1",
    "Base URL",
    env_vars=("AI_BASE_URL", "HACK_CLUB_AI_BASE_URL"),
)
s(
    "ai.api_key",
    "secret",
    "",
    "API key",
    env_vars=("AI_API_KEY", "HACK_CLUB_AI_API_KEY"),
)
section(
    "ai_models", "Models", "Which model does which job.", page="ai", export_group="ai"
)
for _key, _attr, _default, _label in (
    ("title", "ai_title_model", "anthropic/claude-haiku-5.5", "Ticket titles"),
    ("category", "ai_category_model", "jev-latest", "Category tags"),
    ("credit", "ai_credit_model", "jev-latest", "Who gets credit"),
    ("stale", "ai_stale_model", "jev-latest", "Stale ticket check"),
    ("help", "ai_help_model", "anthropic/claude-haiku-5.5", "Ask AI"),
    ("faq", "ai_faq_model", "jev-latest", "FAQ matching"),
):
    s(
        f"ai.{_key}_model",
        "str",
        _default,
        _label,
        env_vars=(f"AI_{_key.upper()}_MODEL",),
        attr=_attr,
    )

section(
    "prompts",
    "AI prompts",
    "The instructions given to the AI. A bad edit can break a feature; each can be reset.",
    page="ai",
    export_group="ai",
)
s(
    "prompt.title_system",
    "text",
    "You are a helpful assistant that helps organise tickets for a support team. "
    "You're going to take in a message and give it a title. "
    "The title will be used for internal dashboards, short ticket lists, and other similar places. "
    "You will return no other content. Use proper sentence case, not title case. Avoid quote marks. "
    "Even if it's silly please summarise it. You can see attached images, PDFs and text files, "
    "but not other kinds of file. Use no more than 7 words, but as few as possible. "
    "Correctly capitalise terms like VSCode, PyCharm, API, and GitHub.",
    "Ticket titles",
    advanced=True,
)
s(
    "prompt.category_instructions",
    "text",
    "Which internal tracking category should this ticket be labeled as?",
    "Category tags",
    advanced=True,
)
s(
    "prompt.credit_instructions",
    "text",
    "Pick who gets credit for helping with this ticket. Choose the person who did the "
    "most to answer or solve the poster's question, judged by the substance of their "
    "replies, not just how many. Each reply has a 'role': 'poster' is the person who "
    "asked; everyone else is a helper or a community member, and community members "
    "are just as eligible as helpers. The poster staying silent, not thanking anyone, "
    "or leaving the channel does NOT mean nobody helped. Ignore replies that add "
    "nothing (thanks, +1, chatter). A redirect, link or pointer to the right resource "
    "(e.g. a form, channel or doc) IS a real answer and deserves credit, even if the "
    "question was about something else or the poster never "
    "replied. If anyone made a genuine attempt to help a real person, pick them.",
    "Who gets credit",
    advanced=True,
)
s(
    "prompt.junk_instructions",
    "text",
    "Default to genuine. Answer junk ONLY if the original post is itself unmistakably "
    "a test, spam, gibberish or a joke. Vague, short, off-topic, mistaken-channel, "
    "advertising, greeting, or poorly worded posts, and posts where a helper replied, "
    "are genuine.",
    "Is the ticket junk",
    advanced=True,
)
s(
    "prompt.stale_instructions",
    "text",
    "This support ticket has had no activity for a while. Should it be closed? "
    "Close it if the question was answered, the poster was redirected to another channel "
    "or resource (that counts as solved), a helper asked a follow-up and the poster never "
    "replied, the poster stopped replying or said thanks, or it is spam/test/nonsense/greeting. "
    "Keep it open ONLY if (a) nobody has replied to a real question yet, or (b) the poster's "
    "last message is a real question or complaint that no one answered or acted on.",
    "Stale ticket check",
    advanced=True,
)
s(
    "prompt.ask_ai_extra",
    "text",
    "",
    "Ask AI: extra instructions",
    "Added to the end of the built-in instructions. For example facts about your program.",
    advanced=True,
)
s(
    "prompt.ask_ai_directory",
    "text",
    "",
    "Ask AI: where to send people",
    "A list of other help channels and who handles what, one per line. "
    "Write channels as <#C0123456789>.",
    advanced=True,
)
s(
    "prompt.faq_extra",
    "text",
    "",
    "FAQ matching: extra instructions",
    "Added to the end of the built-in instructions.",
    advanced=True,
)

# ---------------------------------------------------------------------------
# Integrations
# ---------------------------------------------------------------------------
section(
    "integrations",
    "Integrations",
    "Other services the bot can use. All optional.",
    page="integrations",
    export_group="integrations",
)
s(
    "feature.flaron",
    "bool",
    False,
    "Check identity verification (Flaron)",
    "Tells FAQ matching whether the asker is verified. Nothing else is sent to the AI.",
)
s(
    "integrations.flaron_url",
    "url",
    "https://flaron.halceon.dev",
    "Flaron URL",
    env_vars=("FLARON_URL",),
    attr="flaron_url",
    depends_on="feature.flaron",
)
s(
    "feature.promote_guests",
    "bool",
    False,
    "Promote guests who post to full members (Flaron)",
    "When a multi-channel guest posts in the help channel, ask Flaron to make them a full member.",
)
s(
    "integrations.prometheus_url",
    "url",
    "https://prometheus.hackclub.com",
    "Prometheus URL",
    "Audited message deletion.",
    env_vars=("PROMETHEUS_BASE_URL",),
    attr="prometheus_base_url",
)
s(
    "integrations.prometheus_api_key",
    "secret",
    "",
    "Prometheus API key",
    "Leave empty to delete with the user token instead (needs a workspace admin's token).",
    env_vars=("PROMETHEUS_API_KEY",),
    attr="prometheus_api_key",
)
s(
    "integrations.uptime_url",
    "secret",
    "",
    "Uptime ping URL",
    "Fetched after each new ticket is handled. Kept secret, since ping URLs usually contain their own token.",
    validate=_http_url,
    env_vars=("UPTIME_URL",),
    attr="uptime_url",
)
section(
    "logging",
    "Logging",
    "",
    page="integrations",
    export_group="integrations",
)
s(
    "logging.level",
    "choice",
    "INFO",
    "Log level",
    choices=LOG_LEVELS,
    env_vars=("LOG_LEVEL_STDERR", "LOG_LEVEL"),
)
s(
    "logging.otel_endpoint",
    "url",
    "",
    "OpenTelemetry logs endpoint",
    "Takes effect after a restart.",
    env_vars=("OTEL_EXPORTER_OTLP_LOGS_ENDPOINT",),
    attr="otel_logs_url",
    advanced=True,
)
s(
    "logging.otel_basic_auth",
    "secret",
    "",
    "OpenTelemetry basic auth (user:pass)",
    env_vars=("OTEL_EXPORTER_OTLP_LOGS_BASIC_AUTH",),
    attr="otel_logs_basic_auth",
    advanced=True,
)
s(
    "logging.otel_service_name",
    "str",
    "nephthys",
    "OpenTelemetry service name",
    env_vars=("OTEL_SERVICE_NAME",),
    attr="otel_service_name",
    advanced=True,
)
s(
    "logging.otel_level",
    "choice",
    "INFO",
    "OpenTelemetry log level",
    choices=LOG_LEVELS,
    env_vars=("LOG_LEVEL_OTEL",),
    attr="log_level_otel",
    advanced=True,
)

# ---------------------------------------------------------------------------
# Passthrough
# ---------------------------------------------------------------------------
section(
    "passthrough",
    "Passthrough",
    "Slack requests Nephthys does not handle are sent on to your own server, so "
    "your code can add buttons, commands and events to the same Slack app.",
    page="passthrough",
    export_group="passthrough",
)
s("feature.passthrough", "bool", False, "Forward unhandled requests")
s(
    "passthrough.url",
    "url",
    "",
    "Forward to",
    "Your server's Slack request URL. Requests arrive with Slack's own signature "
    "headers, so verify them with this app's signing secret. The URL is visible "
    "in History and exports, so do not put a token in it.",
    depends_on="feature.passthrough",
)
s(
    "passthrough.copy_all_events",
    "bool",
    False,
    "Also copy events Nephthys handles",
    "Your server sees every event, including messages in the help channel.",
    depends_on="feature.passthrough",
)
s(
    "passthrough.timeout",
    "float",
    2.5,
    "Seconds to wait for your server",
    "Slack gives up after 3 seconds.",
    minimum=0.2,
    maximum=2.8,
    depends_on="feature.passthrough",
    advanced=True,
)

# ---------------------------------------------------------------------------
# Messages. Helpers can edit these.
# ---------------------------------------------------------------------------
M = dict(admin_only=False, page="messages", export_group="messages")

section(
    "msg_new", "New ticket", "Sent in the thread when someone asks a question.", **M
)
# A URL rather than a message, but it lives here because helpers maintain it
s(
    "msg.faq_link",
    "url",
    "",
    "FAQ link",
    "Used by the {faq_link} placeholder in other messages.",
    env_vars=("FAQ_LINK",),
)
msg(
    "first_ticket_create",
    "hey (user), welcome! someone will be along to help you soon.\n"
    "once your question has been answered, please hit the button below to mark it as resolved.",
    "Welcome for a first-time poster",
    placeholders=("user",),
)
msg(
    "ticket_create",
    "someone will be along to help you soon.\n"
    "once your question has been answered, please hit the button below to mark it as resolved.",
    "Welcome for everyone else",
    placeholders=("user",),
)
msg(
    "wait_time_estimate",
    "_typical wait right now: about {wait}_",
    "Typical wait line",
    "Shown under the welcome once there is enough history.",
    placeholders=("wait",),
)
msg("resolve_ticket_button", "Mark as resolved", "Resolve button label")
msg("ask_ai_button", "BETA ask ai", "Ask AI button label")
msg(
    "thread_broadcast_delete",
    "hey! please keep your messages *all in one thread* to make it easier to read. "
    "i've removed that message from the channel for you.",
    "When a thread reply was also sent to the channel",
)

section("msg_resolve", "Resolving and reopening", "", **M)
msg(
    "ticket_resolve",
    "this post has been marked as resolved by <@{user_id}>. if you have any more "
    "questions, please make a new post in <#{help_channel}>.",
    "Ticket resolved",
    placeholders=("user_id",),
)
msg(
    "ticket_resolve_stale",
    "this post is a bit old, so i've closed it. if you still need help, please make a "
    "new post in <#{help_channel}>.",
    "Ticket closed for being stale",
    placeholders=("user_id",),
)
msg(
    "ticket_reopen",
    "<@{helper_slack_id}> has reopened this post. someone will be with you shortly.",
    "Ticket reopened",
    placeholders=("helper_slack_id",),
)
msg("reopen_button", "Re-open thread", "Reopen button label")
msg(
    "stale_tickets_macro",
    "hey (user), this ticket has been inactive for a while so i'll be closing it.\n"
    "if your question wasn't answered, feel free to make a new post.",
    "Reply of the ?stale macro",
    placeholders=("user",),
)

section("msg_faq", "FAQ replies", "", **M)
msg(
    "faq_suggestion",
    "this part of the faq might answer your question: <{url}|*{question}*>",
    "A matching FAQ entry was found",
    placeholders=("url", "question"),
)
msg(
    "event_channel_suggestion",
    "hey, is this {program}? if so then ask in {channel}",
    "The question looks like it is about one event",
    placeholders=("program", "channel"),
)

section("msg_feedback", "Feedback", "", **M)
msg("feedback_button", "Give feedback", "Feedback button label")
msg(
    "ticket_feedback_text",
    "Feedback really helps us! Thanks <3",
    "Note at the bottom of the feedback form",
)
msg(
    "feedback_thanks",
    "Feedback submitted successfully!",
    "After feedback is sent",
)

section(
    "msg_errors",
    "Notices and errors",
    "Shown only to the person who triggered them.",
    **M,
)
msg(
    "error_resolve_denied",
    "Only helpers or the original poster can mark this thread as resolved.",
    "Not allowed to resolve",
)
msg(
    "error_already_resolved",
    "Cannot mark as resolved: this ticket is already resolved!",
    "Already resolved",
)
msg(
    "error_already_reopened",
    "This thread has already been re-opened!",
    "Already reopened",
)
msg(
    "error_reopen_denied",
    "Only helpers or the original poster can reopen their thread.",
    "Not allowed to reopen",
)
msg(
    "error_feedback_denied",
    "Only the original poster can give feedback on this ticket.",
    "Not allowed to give feedback",
)
msg(
    "error_macro_unknown",
    "`?{name}` is not a valid macro.",
    "Unknown macro",
    placeholders=("name",),
)
msg(
    "error_macro_closed",
    "`?{name}` cannot be run on a closed ticket.",
    "Macro used on a closed ticket",
    placeholders=("name",),
)
msg(
    "error_shortcut_denied",
    "Only helpers can edit or delete my messages.",
    "Not allowed to use a message shortcut",
)
msg(
    "error_shortcut_not_mine",
    "That message wasn't posted by me, so I can't change it.",
    "Shortcut used on someone else's message",
)

section(
    "msg_team",
    "Team messages",
    "Posted in the team and heartbeat channels.",
    **M,
)
msg("heartbeat_online", ":white_check_mark: Bot is online!", "Bot started")
msg(
    "daily_summary",
    "hi there! i've got some stats for you.\n\n"
    "*in the last 24 hours...*\n"
    "*{opened}* tickets were opened and *{closed_from_today}* of them were closed.\n"
    "*{assigned}* have been assigned, and *{still_open}* are still open.\n"
    "*{closed}* tickets were closed in total. well done!\n\n"
    "*today's leaderboard*\n"
    "{leaderboard}\n"
    "{hire}",
    "Daily summary",
    placeholders=(
        "opened",
        "closed_from_today",
        "assigned",
        "still_open",
        "closed",
        "leaderboard",
        "hire",
    ),
)
msg(
    "stale_nudge",
    "<@{assignee}> this ticket is still open and the poster looks like they still need help, please help out!",
    "Reminder to the assigned helper about an inactive ticket",
    placeholders=("assignee",),
)
msg(
    "no_team_members",
    "No members found in the team channel. <@{owner}>",
    "The team channel looks empty",
)

# ---------------------------------------------------------------------------
# Built-in macros (the ones that do more than reply). Reply macros are rows in
# the Macro table and are managed on the Macros page.
# ---------------------------------------------------------------------------
section(
    "builtin_macros",
    "Built-in macros",
    "Macros that do more than send a reply. Each can be switched off or given other names.",
    admin_only=False,
    page="macros",
    export_group="macros",
)
BUILTIN_MACROS = {
    "resolve": "Close the ticket",
    "reopen": "Reopen a closed ticket",
    "stale": "Close the ticket with the stale message",
    "forward": "Forward the thread to another channel",
    "thread": "Remove the bot's replies and reaction from a duplicate",
    "threadrip": "Delete the whole thread",
    "deleteop": "Delete only the original post",
    "tag": "Add a team tag to the ticket",
    "dailystats": "Post the daily summary now",
}
for _name, _what in BUILTIN_MACROS.items():
    s(f"macro.{_name}.enabled", "bool", True, f"?{_name}", _what)
    s(
        f"macro.{_name}.aliases",
        "str",
        "",
        f"Other names for ?{_name}",
        "Separated by spaces, without the question mark.",
        depends_on=f"macro.{_name}.enabled",
    )

# ---------------------------------------------------------------------------
# App Home: the bot's home tab in Slack
# ---------------------------------------------------------------------------
HOME_TABS = {
    "dashboard": ("Dashboard", "Ticket chart and leaderboard"),
    "assigned-tickets": (
        "Assigned Tickets",
        "Open tickets assigned to the person looking",
    ),
    "team-tags": ("Team Tags", "Where helpers subscribe to team tags"),
    "category-tags": ("Category Tags", "The categories the AI sorts tickets into"),
    "my-stats": ("My Stats", "The person's own numbers"),
    "macros": ("Macros", "The reply macros helpers can use"),
}


def _tab_order(value: str) -> None:
    ids = value.split()
    if sorted(ids) != sorted(HOME_TABS):
        raise SettingError("Must list every tab exactly once")


def _short(value: str) -> None:
    if not value.strip():
        raise SettingError("Cannot be empty")
    if len(value) > 40:
        raise SettingError("Too long (40 characters at most)")


section(
    "home_tabs",
    "Tabs",
    "Which tabs the bot's App Home shows in Slack, their names and their order.",
    page="home",
)
s(
    "home.tab_order",
    "str",
    " ".join(HOME_TABS),
    "Tab order",
    validate=_tab_order,
)
for _id, (_label, _what) in HOME_TABS.items():
    s(f"home.tab.{_id}.enabled", "bool", True, f"Show {_label}", _what)
    s(f"home.tab.{_id}.label", "str", _label, f"Name of {_label}", validate=_short)

section(
    "home_options",
    "Options",
    "",
    page="home",
)
s(
    "home.settings_link",
    "bool",
    True,
    "Show an Open settings button",
    "Helpers and admins get a button in the App Home that opens this site.",
)
s(
    "home.manage_in_slack",
    "bool",
    False,
    "Also allow editing macros and category tags from Slack",
    "Off: the App Home lists them and links here to change them. This site has "
    "previews, checks for clashing names and history; the Slack forms do not.",
)

section(
    "msg_home",
    "App Home wording",
    "The headings and notes in the App Home. Slack emoji like :wave: work.",
    admin_only=False,
    page="home",
    export_group="messages",
)
for _name, _default, _label, _placeholders in (
    ("home_title", "{app_title}", "Title at the top", ()),
    ("home_settings_button", "Open settings", "Settings button", ()),
    ("home_loading", ":hourglass_flowing_sand: loading...", "While a tab loads", ()),
    ("home_dashboard_heading", "Tickets", "Dashboard heading", ()),
    ("home_no_chart", "No ticket chart to show yet.", "When there is no chart", ()),
    ("home_leaderboard_heading", "Leaderboard", "Leaderboard heading", ()),
    ("home_assigned_heading", "Your assigned tickets", "Assigned tickets heading", ()),
    ("home_assigned_empty_title", "No assigned tickets", "Nothing assigned: title", ()),
    (
        "home_assigned_empty",
        "You don't have any assigned tickets right now.",
        "Nothing assigned: text",
        (),
    ),
    ("home_not_helper_title", "You're not a helper", "Not a helper: title", ()),
    (
        "home_not_helper",
        "Only helpers can be assigned tickets, so there is nothing for you here.",
        "Not a helper: text",
        (),
    ),
    ("home_view_ticket_button", "View ticket", "View ticket button", ()),
    ("home_team_tags_heading", "Team tags", "Team tags heading", ()),
    (
        "home_team_tags_intro",
        "Subscribe to a tag to get a DM when a ticket is given it.",
        "Team tags intro",
        (),
    ),
    ("home_team_tags_empty", "There are no team tags yet.", "No team tags", ()),
    ("home_subscribe_button", "Subscribe", "Subscribe button", ()),
    ("home_unsubscribe_button", "Unsubscribe", "Unsubscribe button", ()),
    ("home_category_tags_heading", "Category tags", "Category tags heading", ()),
    (
        "home_category_tags_intro",
        "The AI picks one of these for each new ticket.",
        "Category tags intro",
        (),
    ),
    (
        "home_category_tags_empty",
        "There are no category tags yet.",
        "No category tags",
        (),
    ),
    ("home_macros_heading", "Macros", "Macros heading", ()),
    (
        "home_macros_intro",
        "Type one of these in a ticket thread to send its reply.",
        "Macros intro",
        (),
    ),
    ("home_macros_empty", "There are no reply macros yet.", "No macros", ()),
    (
        "home_manage_on_site",
        "Add or change these on <{settings_url}|the bot's website>.",
        "Link to this site",
        ("settings_url",),
    ),
    ("home_stats_heading", "Your stats", "My Stats heading", ()),
    (
        "home_stats",
        "*{closed}* tickets resolved with your help, *{closed_week}* in the last 7 days.\n"
        "*{assigned}* open tickets assigned to you.\n"
        "*{opened}* questions asked by you.",
        "My Stats text",
        ("closed", "closed_week", "assigned", "opened"),
    ),
):
    msg(_name, _default, _label, placeholders=_placeholders)
