# Starting up an instance that was configured with the old environment variables.
import os

import pytest

from nephthys.config.legacy import load_settings
from nephthys.config.legacy import unused_env_vars
from nephthys.config.store import ReadOnlySettings
from nephthys.config.store import SettingsStore

OLD_ENV = {
    "SLACK_BOT_TOKEN": "xoxb-old",
    "SLACK_USER_TOKEN": "xoxp-old",
    "SLACK_SIGNING_SECRET": "old-signing",
    "SLACK_HELP_CHANNEL": "C0OLDHELP01",
    "SLACK_TICKET_CHANNEL": "C0OLDTICK01",
    "SLACK_BTS_CHANNEL": "C0OLDTEAM01",
    "SLACK_MAINTAINER_ID": "U0OLDMAINT1",
    "PROGRAM": "flavortown",
    "APP_TITLE": "helper heidi",
    "ENABLE_FEEDBACK": "true",
    # values an old instance could have that the new settings would reject
    "AI_HELP_MIN_TICKETS": "999999",
    "DAILY_SUMMARY_MAX_TICKETS": "100000",
}


@pytest.fixture()
def old_env(monkeypatch):
    for key, value in OLD_ENV.items():
        monkeypatch.setenv(key, value)


async def test_without_secret_key_the_old_variables_still_run_the_bot(
    old_env, monkeypatch
):
    monkeypatch.delenv("SECRET_KEY")
    store = SettingsStore()
    assert await load_settings(store) == "legacy"
    assert store.get("slack.bot_token") == "xoxb-old"
    assert store.get("channels.help") == "C0OLDHELP01"
    assert store.get("feature.feedback") is True
    assert store.get("setup.complete") is True
    with pytest.raises(ReadOnlySettings):
        await store.set_many({"stale.days": 3})


async def test_without_secret_key_or_old_variables_nothing_is_configured(monkeypatch):
    monkeypatch.delenv("SECRET_KEY")
    store = SettingsStore()
    assert await load_settings(store) == "legacy"
    assert store.get("setup.complete") is False


def test_unused_variables_are_listed_for_cleanup(old_env, monkeypatch):
    monkeypatch.setenv("HCA_CLIENT_ID", "x")
    names = unused_env_vars()
    assert (
        "SLACK_BOT_TOKEN" in names and "PROGRAM" in names and "HCA_CLIENT_ID" in names
    )
    assert "SECRET_KEY" not in names and "DATABASE_URL" not in names


@pytest.mark.db
async def test_adding_a_secret_key_copies_the_old_variables_into_the_database_once(
    old_env,
):
    import asyncpg

    conn = await asyncpg.connect(os.environ["DATABASE_URL"])
    await conn.execute('TRUNCATE "Setting", "ConfigChange" RESTART IDENTITY CASCADE')

    store = SettingsStore()
    assert await load_settings(store) == "migrated"
    assert store.get("slack.bot_token") == "xoxb-old"
    assert store.get("general.app_title") == "helper heidi"
    assert store.get("setup.complete") is True
    assert store.get("ai.help_min_tickets") == 10000
    assert store.get("summary.max_tickets") == 50  # out of range, so the default

    stored = dict(await conn.fetch('SELECT "key", "value" FROM "Setting"'))
    assert "xoxb-old" not in str(stored)  # encrypted at rest
    assert stored["channels.help"] == '"C0OLDHELP01"'
    history = await conn.fetch('SELECT "source", "newValue" FROM "ConfigChange"')
    assert {row["source"] for row in history} == {"env migration"}
    assert "xoxb-old" not in str([row["newValue"] for row in history])

    # a later start reads the database and ignores the environment
    os.environ["SLACK_BOT_TOKEN"] = "xoxb-changed-in-env"
    again = SettingsStore()
    assert await load_settings(again) == "database"
    assert again.get("slack.bot_token") == "xoxb-old"
    await conn.execute('TRUNCATE "Setting", "ConfigChange" RESTART IDENTITY CASCADE')
    await conn.close()
    os.environ.pop("SLACK_BOT_TOKEN", None)
