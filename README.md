# Nephthys Ultra

Nephthys is the bot behind Slack help channels: every question becomes a
ticket, helpers get the tools to answer it, and the team sees how the channel
is doing.

This version is configured entirely from its own web UI. Deploy it on Hack Club
Orchard from a template, open the site, follow the setup wizard, and from then
on every message, feature, macro, tag and credential is a setting you change in
the browser. No code edits, no environment variables, no redeploys.

- [Deploying on Orchard](docs/deployment.md)
- [Configuring the bot](docs/configuration.md)
- [API](docs/api.md)
- [Contributing](docs/contributing.md)

## Features

### Category tags

Category tags are used to classify tickets into broader categories such as "Fulfillment", "Identity", or "Platform Issues". When a new ticket is created, AI analyzes the message content and automatically assigns the most relevant category tag.

Helpers can reassign these tags in the private tickets channel if the AI suggestion is incorrect. Switch it off in Features to only tag tickets by hand.

### Team tags

Team tags let you tag tickets that are the responsibility of a specific group of people (or perhaps just one person). E.g. you could have tags for Fufillment, Hack Club Auth, Onboarding flow, etc.

You can add team tags to tickets in the private tickets channel or with the macro `?tag <tag_name>`. This will DM the people who are specialised in responding to those issues and have it show up in their assigned tickets.
You can assign yourself to get notified for specific tags on the app home

### FAQ links

Point Nephthys at your FAQ in Features: a Slack canvas (its `F...` ID), a page on a website (its address), or both. It reads them on startup and every 15 minutes. On a web page, questions are taken from headings, expandable sections and the page's FAQ data for search engines, and people are linked straight to the matching question. When a new ticket comes in, AI picks the FAQ question that answers it (if any) and replies in the thread with a direct link to it. Each top-level bullet in the canvas is treated as a question, with the bullets nested under it as the answer. Needs an AI key and a user token.

If you also name the canvas question whose answer lists each event followed by its help channel, AI can tell when a question is about one specific event and replies with "hey, is this *event*? if so then ask in *channel*" (editable on the Messages page), instead of the generic events link.

### Macros

Send one of these in an open thread and something happens:

- `?resolve` (or `?close`) - close the ticket, same as the resolve button
- `?reopen` - reopen a closed ticket
- `?forward #channel` - forward the thread to another channel
- `?threadrip <reason>` - delete the whole thread
- `?deleteop` - delete only the original post
- `?stale` - close a stale ticket with a polite message
- `?tag <tag_name>` - add a team tag to the ticket
- `?thread` - remove the reaction and the bot's replies to unclutter duplicates
- `?faq`, `?hii` - example reply macros, created on first start

Reply macros are yours to define: add, edit, reorder and delete them on the
Macros page of the web UI, give them other names, and switch any built-in macro
off or rename it.

### Leaderboard

At midnight UK time each day, you get to see the stats for the day in the team channel, as well as a summary of open tickets that are over 10 days old or haven't had a message in 3 days.

Helpers can see more detailed stats at any time on the app home for the bot!

### Assigned Tickets

When you send a message in a help thread, that thread is assigned to you and it is up to you to resolve it. You can see a list of threads waiting for you on the app home - just select the Assigned Tickets tab at the top

### Passthrough and message shortcuts

Run your own code on the same Slack app: requests Nephthys does not handle are
forwarded to a URL you set. Helpers can also edit or delete the bot's messages
from the message menu in Slack. Both are described in
[docs/configuration.md](docs/configuration.md).

## Running it locally

You need Python 3.13+, [uv](https://docs.astral.sh/uv/), a Postgres database, a
Slack workspace where you can install apps, and a tunnel (for example
`cloudflared` or `ngrok`) so Slack can reach your machine.

```sh
docker run --name nephthys-postgres -e POSTGRES_PASSWORD=postgres -p 5432:5432 -d postgres
git clone https://github.com/alextheradu/nephthys-ultra
cd nephthys-ultra
uv sync
cp .env.sample .env          # then set SECRET_KEY and SETUP_PASSWORD
uv run piccolo migrations forwards nephthys
uv run nephthys
```

Start your tunnel, open its HTTPS address, and follow the setup wizard. The
wizard builds the Slack app manifest for that address.

## Tests

```sh
uv run pytest                                                  # unit tests
TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/nephthys_test \
  uv run pytest                                                # plus the end-to-end tests
```

The end-to-end tests drive the whole web UI and the bot against a real
database with Slack faked. They empty the database they are pointed at, so give
them their own.
