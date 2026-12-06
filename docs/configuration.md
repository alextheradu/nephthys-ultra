# Configuring Nephthys

Everything is configured in the web UI at the bot's own address. Changes apply
straight away; nothing needs a restart or a redeploy.

## Who can change what

| Who | How they get it | What they can do |
| --- | --- | --- |
| Anyone in the workspace | Sign in with Slack | Create API keys for the stats API (the Lobby) |
| Helpers | Being a member of the team channel | Edit messages, macros and tags; see the change history |
| Admins | See below | Everything: credentials, channels, features, AI, passthrough, users, export and import |

Admins are: whoever ran setup, the maintainer, the creator of the team channel,
and anyone an admin promotes on the Users page. Where Slack lets the bot read
them (an organisation admin's user token on Enterprise Grid), the team
channel's managers are admins too. The Users page says whether that is working.

## The pages

- **Messages.** Every message the bot sends, with a live preview and a "send
  test to me" button. Placeholders in curly braces are filled in when the
  message is sent; the ones each message accepts are shown under it.
- **Macros.** Replies helpers trigger by typing `?name` in a thread. Add your
  own, give them other names, reorder them, switch the built-in ones off.
- **Tags.** Team tags and category tags.
- **App Home.** The bot's home tab in Slack: which tabs it shows, their names
  and order, an "Open settings" button for the team, every heading and note in
  it, and whether macros and category tags can also be edited from Slack.
- **Features.** A switch for every part of the bot, with its numbers next to it.
  Also where you upload the bot's **logo**: it is shown on this site and used as
  the picture on the bot's Slack messages. (Slack does not let an app change its
  own profile picture, so the page also explains how to set that one by hand.)
- **AI.** Provider, API key, a model per task, and the prompts (under
  Advanced, each with reset to default).
- **Channels.** Where the bot works and who the maintainer is.
- **Slack app.** Credentials, socket mode, the app manifest, and an "extra
  manifest" box for your own scopes, commands and events.
- **Passthrough.** See below.
- **Integrations.** Flaron, Prometheus, an uptime ping, logging.
- **Users.** Helpers and admins, and why each has their role.
- **Export / Import.** See below.
- **History.** Every change, who made it, and a roll back button.
- **Status.** Slack connection, missing permissions, scheduled jobs, the recent
  log, and a switch to pause the bot.

Secrets (tokens, API keys) are write-only: the UI shows whether one is set and
its last four characters, never the value. They are encrypted in the database.

## Moving settings between instances

**Export** downloads a JSON file. Tick what to include: messages, macros,
tags, features, AI settings, integrations, passthrough, channels, credentials.
Channels and credentials are off by default because they differ per instance.
Credentials are encrypted with a passphrase you choose.

**Import** reads such a file, lets you pick which parts to apply, and shows
exactly what would change before anything does. Macros and tags can be merged
into what is there or replace it. Settings the file gets wrong are skipped and
listed; the rest still import. Imports show up in History.

## Passthrough: your own code on the same Slack app

A Slack app has one request URL, and Nephthys owns it. With passthrough on,
Nephthys handles what is hers and forwards everything else to a URL you set,
so your own server can add buttons, shortcuts, slash commands, modals and
events to the same bot.

- Requests are forwarded unchanged, with Slack's signature headers. Verify
  them with the app's signing secret, exactly as if Slack had called you.
- For buttons, commands and modals your server's response is passed back to
  Slack, so answer within the time limit (2.5 seconds by default). If your
  server is slow or down, Slack still gets an empty OK.
- Events are forwarded in the background. That includes events Nephthys has a
  handler for but ignores, such as messages outside the help channel. Tick
  "also copy events Nephthys handles" to receive everything.
- Add the scopes, commands and events your code needs in **Slack app, Extra
  manifest**. It is merged into the manifest Nephthys generates. To fill it in
  from an app you already have, paste that app's manifest under "Already have
  a Slack app?" on the same page: it adds what Nephthys needs, shows what
  changed, and can save the rest of your manifest as the extra manifest.
- Passthrough needs Slack to call this site, so it does not work in socket
  mode.

The page has a "send test request" button and a log of recent forwards.

## Message shortcuts

Helpers can fix or remove a message the bot posted: in Slack open the message's
menu, More message shortcuts, then **Edit bot message** or **Delete bot
message**. Buttons on an edited message are kept. Both are recorded in History.
The switch is in Features.

## Debug access for AI tools (MCP)

An AI assistant such as Claude Code can look at a running instance to help
debug it. On the Status page, **Switch on and create a token**, then run the
command it shows once in a terminal:

```
claude mcp add --transport http nephthys https://your-bot/mcp --header "Authorization: Bearer <token>"
```

The assistant can then read status, logs, settings (never secrets), recent
changes, the FAQ and what Slack has been sending, and can ask the bot to
reconnect to Slack. The token is shown once; replace or revoke it on the Status
page, or switch the whole thing off in Features.

By default it cannot change settings. To allow that, switch on **Let AI tools
change settings** in Features. The assistant can then change and reset any
setting except secrets (tokens, keys), which stay in the web UI. Treat the
token like an admin password while this is on: changes are recorded in History
with the source `mcp` and can be rolled back there.

## Environment variables

Only three, all set by the Orchard template:

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | The Postgres database, where all settings live |
| `SECRET_KEY` | Encrypts secrets in the database and signs sessions. Never change it |
| `SETUP_PASSWORD` | Opens the setup wizard and the repair page |

Optional: `PORT` (default 3000) and `ENVIRONMENT=development` for local work.

Without `SECRET_KEY` the bot runs in legacy mode: it reads the old environment
variables and the web UI is off. See
[Upgrading an instance from before the web UI](deployment.md#upgrading-an-instance-from-before-the-web-ui).

## AI provider

Any OpenAI-compatible API works. The default is
[Hack Club AI](https://ai.hackclub.com/). Nephthys sends Slack messages to the
model, so to comply with the
[Slack scraping policy](https://news.hackclub.com/news/scraping-use-policy/)
use a provider that does not train on your prompts.

Category tags, crediting, the stale check and FAQ matching use a decision model
(Jev) at `<base URL>/jev/systemone`. Providers without that endpoint skip those
features and log an error.
