import re

import pytest

from nephthys.config import crypto
from nephthys.config.legacy import collect_from_env
from nephthys.config.registry import coerce
from nephthys.config.registry import GLOBAL_PLACEHOLDERS
from nephthys.config.registry import REGISTRY
from nephthys.config.registry import SECTIONS
from nephthys.config.registry import SettingError
from nephthys.config.render import Message
from nephthys.config.render import render
from nephthys.config.store import MemoryBackend
from nephthys.config.store import ReadOnlySettings
from nephthys.config.store import settings
from nephthys.config.store import SettingsInvalid
from nephthys.config.store import SettingsStore


# -- registry -----------------------------------------------------------------
def test_every_default_is_a_valid_value():
    for key, defn in REGISTRY.items():
        assert coerce(defn, defn.default) == defn.default, key


def test_defaults_name_no_program_and_no_workspace():
    """The shipped template must be generic: no Slack IDs, no workspace links."""
    slack_id = re.compile(r"\b[CUWBT]0[A-Z0-9]{7,}\b")
    for key, defn in REGISTRY.items():
        if not isinstance(defn.default, str):
            continue
        assert not slack_id.search(defn.default), key
        assert "hackclub.slack.com" not in defn.default, key
        assert ":rac_" not in defn.default, key


def test_global_placeholders_point_at_real_settings():
    for name, key in GLOBAL_PLACEHOLDERS.items():
        assert key in REGISTRY, name


def test_depends_on_points_at_a_switch():
    for key, defn in REGISTRY.items():
        if defn.depends_on:
            assert REGISTRY[defn.depends_on].type == "bool", key


def test_every_section_is_used():
    used = {d.section for d in REGISTRY.values()}
    assert used == set(SECTIONS)


@pytest.mark.parametrize(
    "key,raw,expected",
    [
        ("feature.feedback", "true", True),
        ("feature.feedback", "off", False),
        ("feature.feedback", False, False),
        ("stale.days", "14", 14),
        ("faq.min_confidence", "0.75", 0.75),
        ("channels.help", " C0123456789 ", "C0123456789"),
        ("ai.base_url", "https://example.com/v1/", "https://example.com/v1"),
        ("msg.ticket_create", "hi\r\nthere", "hi\nthere"),
        ("permissions.tag_editors", "admins", "admins"),
    ],
)
def test_coerce_accepts(key, raw, expected):
    assert coerce(REGISTRY[key], raw) == expected


@pytest.mark.parametrize(
    "key,raw",
    [
        ("feature.feedback", "maybe"),
        ("stale.days", "0"),
        ("stale.days", "1.5"),
        ("stale.days", "lots"),
        ("stale.days", True),
        ("faq.min_confidence", "2"),
        ("faq.min_confidence", "nan"),
        ("channels.help", "#help"),
        ("ai.base_url", "ftp://example.com"),
        ("ai.base_url", "javascript:alert(1)"),
        ("permissions.tag_editors", "everyone"),
        ("summary.timezone", "Mars/Olympus"),
        ("msg.ticket_create", "hello {nope}"),
        ("msg.ticket_create", "x" * 20001),
        ("msg.ticket_create", 5),
        ("general.app_title", "a\x00b"),
    ],
)
def test_coerce_rejects(key, raw):
    with pytest.raises(SettingError):
        coerce(REGISTRY[key], raw)


def test_messages_may_use_their_own_and_global_placeholders():
    text = "hi {user} (user), see {faq_link} in <#{help_channel}> about {wait}"
    assert coerce(REGISTRY["msg.wait_time_estimate"], text) == text


# -- rendering ----------------------------------------------------------------
def test_format_never_raises_on_odd_braces():
    message = Message('json {"a": 1} and {user_id} and {unknown} and { and }')
    assert (
        message.format(user_id="U1") == 'json {"a": 1} and U1 and {unknown} and { and }'
    )


def test_render_fills_globals_and_user(monkeypatch):
    store_values = {"channels.help": "C0HELP", "msg.faq_link": "https://faq.example"}
    monkeypatch.setattr(settings, "_values", store_values)
    out = render(
        "hey {user}, (user): <#{help_channel}> {faq_link} {wait}",
        user="sam",
        wait="5 min",
    )
    assert out == "hey sam, sam: <#C0HELP> https://faq.example 5 min"


def test_render_keeps_user_token_for_old_call_sites(monkeypatch):
    monkeypatch.setattr(settings, "_values", {})
    assert render("hey {user}").replace("(user)", "sam") == "hey sam"


# -- crypto -------------------------------------------------------------------
def test_secret_roundtrip_and_wrong_key():
    token = crypto.encrypt("xoxb-123", "key-one")
    assert "xoxb-123" not in token
    assert crypto.decrypt(token, "key-one") == "xoxb-123"
    with pytest.raises(crypto.DecryptionError):
        crypto.decrypt(token, "key-two")
    with pytest.raises(crypto.DecryptionError):
        crypto.decrypt("not a token", "key-one")


def test_passphrase_roundtrip_and_wrong_passphrase():
    blob = crypto.encrypt_with_passphrase('{"a": 1}', "correct horse")
    assert crypto.decrypt_with_passphrase(blob, "correct horse") == '{"a": 1}'
    with pytest.raises(crypto.DecryptionError):
        crypto.decrypt_with_passphrase(blob, "wrong")
    with pytest.raises(crypto.DecryptionError):
        crypto.decrypt_with_passphrase({"salt": "!!", "data": "x"}, "correct horse")


def test_session_secret_differs_from_encryption_key():
    assert crypto.session_secret("k") != crypto.session_secret("k2")
    assert "k" != crypto.session_secret("k")


# -- store --------------------------------------------------------------------
async def test_store_saves_all_or_nothing():
    store = SettingsStore()
    backend = MemoryBackend()
    await store.load(backend)
    with pytest.raises(SettingsInvalid) as e:
        await store.set_many({"stale.days": 3, "channels.help": "nope", "bogus.key": 1})
    assert set(e.value.errors) == {"channels.help", "bogus.key"}
    assert backend.rows == {} and store.get("stale.days") == 7


async def test_store_encrypts_secrets_and_redacts_history():
    store = SettingsStore()
    backend = MemoryBackend()
    await store.load(backend)
    changed = await store.set_many(
        {"slack.bot_token": "xoxb-very-secret", "stale.days": 9}, user_id=4
    )
    assert changed == {"slack.bot_token", "stale.days"}
    assert store.get("slack.bot_token") == "xoxb-very-secret"
    assert "xoxb-very-secret" not in str(backend.rows)
    assert "xoxb-very-secret" not in str([(c.old, c.new) for c in backend.changes])
    # and it loads back
    again = SettingsStore()
    await again.load(backend)
    assert again.get("slack.bot_token") == "xoxb-very-secret"
    assert again.get("stale.days") == 9


async def test_store_survives_a_changed_secret_key(monkeypatch):
    store = SettingsStore()
    backend = MemoryBackend()
    await store.load(backend)
    await store.set_many({"slack.bot_token": "xoxb-1", "stale.days": 9})
    monkeypatch.setenv("SECRET_KEY", "a-different-key")
    again = SettingsStore()
    await again.load(backend)
    assert again.get("slack.bot_token") == ""
    assert again.undecryptable == {"slack.bot_token"}
    assert again.get("stale.days") == 9


async def test_store_ignores_unknown_stored_keys():
    store = SettingsStore()
    await store.load(MemoryBackend({"from.the.future": 1, "stale.days": 4}))
    assert store.get("stale.days") == 4


async def test_store_unchanged_values_are_not_recorded():
    store = SettingsStore()
    backend = MemoryBackend()
    await store.load(backend)
    assert await store.set_many({"stale.days": 7}) == set()
    assert backend.changes == []


async def test_store_reset_and_listeners():
    store = SettingsStore()
    await store.load(MemoryBackend())
    seen = []
    store.on_change(lambda keys: seen.append(keys))

    def broken(keys):
        raise RuntimeError("listener bug")

    store.on_change(broken)
    await store.set_many({"stale.days": 3})
    await store.reset(["stale.days", "channels.help"])
    assert store.get("stale.days") == 7 and store.is_default("stale.days")
    assert seen == [{"stale.days"}, {"stale.days"}]


async def test_read_only_store_refuses_writes():
    store = SettingsStore()
    store.load_values({"stale.days": 2}, read_only=True)
    with pytest.raises(ReadOnlySettings):
        await store.set_many({"stale.days": 3})
    assert store.get("stale.days") == 2


# -- old environment variables ------------------------------------------------
def test_collect_from_env_maps_old_variables():
    values = collect_from_env(
        {
            "SLACK_BOT_TOKEN": "xoxb-1",
            "SLACK_HELP_CHANNEL": "C0HELP00001",
            "SLACK_BTS_CHANNEL": "C0TEAM00001",
            "SLACK_MAINTAINER_ID": "U0MAINT0001",
            "PROGRAM": "flavortown",
            "APP_TITLE": "helper heidi",
            "ENABLE_FEEDBACK": "true",
            "DAILY_SUMMARY": "false",
            "STALE_TICKET_DAYS": "5",
            "AI_HELP_MIN_TICKETS": "-1",
            "HACK_CLUB_AI_API_KEY": "sk-old",
            "AI_CATEGORY_MODEL": "jev-2",
            "SLACK_APP_TOKEN": "xapp-1",
            "BASE_URL": "https://bot.example.com/",
            "LOG_LEVEL": "INFO",
        }
    )
    assert values["slack.bot_token"] == "xoxb-1"
    assert values["channels.help"] == "C0HELP00001"
    assert values["people.maintainer"] == "U0MAINT0001"
    assert values["general.program_name"] == "flavortown"
    assert values["feature.feedback"] is True
    assert values["feature.daily_summary"] is False
    assert values["feature.stale_autoclose"] is True and values["stale.days"] == 5
    assert values["feature.ask_ai"] is False
    assert values["ai.api_key"] == "sk-old"
    assert values["ai.faq_model"] == "jev-2"
    assert values["slack.socket_mode"] is True
    assert values["system.base_url"] == "https://bot.example.com"
    # behaviour older instances always had is kept on
    assert (
        values["feature.flaron"] is True
        and values["permissions.tag_editors"] == "admins"
    )


def test_collect_from_env_ignores_bad_values():
    values = collect_from_env(
        {
            "SLACK_HELP_CHANNEL": "not a channel",
            "STALE_TICKET_DAYS": "0",
            "LOG_LEVEL": "LOUD",
        }
    )
    assert "channels.help" not in values
    assert values["feature.stale_autoclose"] is False and "stale.days" not in values
    assert "logging.level" not in values
