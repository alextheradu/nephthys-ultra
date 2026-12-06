# Deploying Nephthys on Hack Club Orchard

A new instance takes a few minutes and no environment variables typed by hand.
After it is deployed, everything is configured in the bot's own web UI.

## 1. Deploy the template

The template lives in [`orchard/template.yml`](../orchard/template.yml). If it
is not in your Orchard organisation's template list yet, add it once (Templates,
New template, paste the file).

Then deploy it and fill in:

| Field | What to put |
| --- | --- |
| App name | Anything, for example `flavortown-help` |
| Domain | Where the bot will live, for example `flavortown-help.hackclub.app` |
| Setup password | A password you make up. You need it in step 2, and again if you ever use the repair page |
| Secret key | Leave empty: one is generated |

The template creates a Postgres database, the bot (one replica) and the public
address, and wires them together.

The image comes from GitHub's container registry, published by the
[Publish image](../.github/workflows/image.yml) workflow on every push to
`main`. If you run a fork, change the image in the template to your fork's.

## 2. Run the setup wizard

Open the domain. The wizard asks for:

1. **The setup password** from step 1.
2. **A Slack app.** Either paste an app configuration token and let Nephthys
   create and install the app, or copy the manifest it shows into
   [api.slack.com/apps](https://api.slack.com/apps) and paste the tokens back.
   A workspace admin should install the app, or deleting threads will need
   Prometheus.
3. **Channels.** The help channel, a private tickets channel and the team
   channel. The bot joins public channels by itself; invite it to private ones
   first.
4. **You.** Sign in with Slack, and you are the first admin.

The bot is live as soon as the wizard finishes.

## Updating

Restart the deployment in Orchard. It pulls the newest image, and database
migrations run on start.

## If something goes wrong

- **Locked out, or Slack says the token is invalid:** open `/setup/repair` and
  enter the setup password. From there you can replace any Slack credential,
  see the manifest the Slack app needs, and make yourself an admin again.
- **The bot is not answering:** the Status page shows whether Slack is
  connected, which channels the bot is missing from, and the recent log.
- **Never change `SECRET_KEY`.** It encrypts the tokens stored in the
  database. If it is lost, the tokens have to be entered again on the repair
  page; nothing else is lost.

## Upgrading an instance from before the web UI

Older instances were configured with about 35 environment variables and a
transcript class in the code. After updating to this version they keep running
from those environment variables (tokens, channels, feature switches), with the
web UI off, until you opt in. One thing changes straight away: the per-program
transcripts are gone from the code, so **the bot's messages become the generic
ones as soon as the instance updates.** Opt in to get them back under your
control:

The Lobby (API key self-service) used Hack Club Auth and is off until you opt
in; existing API keys keep working.

1. Add `SECRET_KEY` (a long random string) and `SETUP_PASSWORD` to the
   deployment and restart.
2. On that first start the old environment variables are copied into the
   database: tokens, channels, feature switches and numbers.
3. Open `/setup/repair`, enter the setup password, and:
   - paste the Slack app's client ID and client secret (Basic Information), so
     Sign in with Slack works;
   - copy the manifest shown there into the Slack app's App Manifest page, so
     it gains the sign-in redirect URL and the message shortcuts. If the app
     has scopes, commands or events of its own, use "Already have a Slack app?"
     under the manifest instead: paste the app's current manifest and you get
     it back with only what Nephthys needs added, the changes highlighted;
   - make yourself an admin if you are not the old `SLACK_MAINTAINER_ID`.
4. The Status page then lists the old environment variables you can delete.

If the database is new but the help channel is not (questions were asked
there before, with this bot or another), import them: **Channels, Past
tickets, Import past tickets**. It reads the help channel's history and
creates a ticket for every question that has none, so the buttons and macros
in older threads work and the stats cover them. Threads with a ✅ become
closed tickets, credited to the last helper who replied. Threads with a 🤔 or
a message still in the tickets channel stay open, unless nobody has written in
them for longer than the stale limit (30 days when stale closing is off).
Everything else is imported as closed. Nothing is posted to Slack, and running
it again only adds what is missing. It starts by itself when the bot connects,
until one full run has finished.

When someone deletes their question and nobody but the bot has answered, the
bot deletes its own replies and the ticket, so no "This message was deleted"
stub is left in the channel. The import does the same for questions deleted
earlier. Threads where a helper or anyone else replied, and tickets that are
assigned or were closed by someone, are kept. Switch this off with **Tidy up
after deleted questions**.

Then put your wording back on the Messages page, re-create any
program-specific macros (`?shipwrights`, `?hackatime`, `?fraud` and `?identity`
are no longer built in) on the Macros page, and export the result so the next
instance can import it.

## Running somewhere other than Orchard

Any host that can run the Docker image next to a Postgres database works. Set
`DATABASE_URL`, `SECRET_KEY` and `SETUP_PASSWORD`, expose port 3000 over HTTPS,
run a single replica, and open the site.
