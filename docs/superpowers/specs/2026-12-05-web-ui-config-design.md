# Nephthys web UI and database-backed configuration

Date: 2026-12-05
Status: approved by the owner, 2026-12-05

## Intent

Running a Nephthys instance today means editing Python (a transcript class per
program), setting about 35 environment variables, and redeploying for every
change. The owner wants to stop touching code and deployment software. After a
one-click deploy on Hack Club Orchard, everything about the bot is configured
in a web UI: tokens, channels, every message, every feature, macros, tags, AI
settings. Settings can be exported from one instance and imported into another.

## Goals

- A web UI where every behaviour of the bot is configurable.
- As few environment variables as possible. Target: three, all filled in by the
  Orchard template (`DATABASE_URL`, `SECRET_KEY`, `SETUP_PASSWORD`).
- Every bot message is editable. Every feature can be switched on or off.
- Changes apply live, without a restart.
- Export selected settings to a file, import them into another instance.
- One-click deploy on Orchard through a template. No env vars typed by hand.
- Existing deployments upgrade without losing behaviour or redoing setup.
- Passthrough: Slack requests Nephthys does not handle are forwarded to a URL
  the owner sets, so their own code can add buttons, commands and events to the
  same Slack app.
- Slack message shortcuts to edit or delete a message Nephthys posted.

## Non-goals

- Multi-program in one deploy. One deploy still serves one program and one
  help channel. (Decided: option A.)
- Managing tickets in the web UI. Tickets stay in Slack and the App Home.
- A React or other built frontend. No Node, no build step.
- Translations.

## Anti-goals

- Any routine change that needs a code edit, an env var or a redeploy.
- A raw database table editor passed off as a settings UI.
- Secrets readable back out of the UI, in logs, in the change history, or in an
  export file unless explicitly included and passphrase-encrypted.
- An upgrade that silently changes what an existing instance says or does.

## Constraints

- Existing stack stays: Python 3.13, Starlette, Jinja, Piccolo on Postgres,
  slack-bolt, APScheduler, one process.
- One replica. The scheduler and the in-memory settings cache assume it. The
  Orchard template fixes replicas at 1.
- The code reads config through a module-level `env` object in about 250
  places (`env.slack_client` 54, `env.slack_help_channel` 36, `env.transcript`
  26, and so on). The Slack `AsyncApp` is built at import time from env tokens.
  Both must change to allow booting with no Slack credentials at all.
- Slack gives an app one request URL for events and one for interactivity.
- The repo has no tests today.
- Organisation naming rule: always "Hack Club", two words, capitalised.

## Approaches

Three ways to build the UI were considered.

1. **Server-rendered pages with htmx, inside the existing app (chosen).** Same
   Starlette and Jinja the lobby already uses. htmx plus a little hand-written
   JavaScript gives the live parts. No build step, one codebase, image barely
   changes. Cost: moving between sections is a page load, and the richer
   widgets (message preview, drag to reorder) are written by hand.
2. **React app plus JSON API.** Slickest result, but a second codebase, a Node
   build in the image, and every setting wired twice. About double the work for
   a difference nobody notices on a settings UI.
3. **Piccolo Admin.** Nearly free, but it is a table editor: no wizard, no
   preview, no export screen, no role split. Rejected.

The owner picked 1, on the understanding that it still includes live message
preview, save without reload, searchable pickers, drag to reorder, settings
search, diffs, dark mode and phone layout.

## Decisions made with the owner

- One program per deploy, with export and import between instances.
- Optimised for Orchard, deployed from an Orchard template.
- GitHub Actions is acceptable only because templates need a prebuilt image.
  If templates turn out to accept a repo to build from, drop the Action.
- Anyone in the team channel can use the web UI.
- Login is Sign in with Slack through the bot's own Slack app. Hack Club Auth
  is dropped (may come back later as an optional extra).
- Admins are the channel managers of the team channel where Slack lets the bot
  read them. Where it does not, admins are: the person who ran setup, the
  creator of the team channel, and anyone an admin promotes in the UI.
- Helpers can edit messages, macros and tags. Admins can also edit
  credentials, channels, feature switches, AI settings, passthrough, users,
  and use export, import and rollback.
- Passthrough means forwarding unhandled Slack requests to the owner's URL.
- Message shortcuts for editing and deleting the bot's messages.

Everything below this line is the designer's call unless marked otherwise.

## Design

### 1. Settings registry

One registry in code declares every setting once: key, type, default, section,
label, help text, whether it is secret, whether it is admin-only, which
placeholders it accepts (for messages), and validation. Types: string,
multiline message, boolean, integer, float, choice, Slack channel, Slack user,
URL, secret.

Everything else is derived from the registry: the settings pages, validation,
export and import, the change history, and the env-var import for existing
instances. Adding a setting is one declaration and it appears in the UI.

Storage:

- `Setting` table: key, JSON value, updated at, updated by.
- `ConfigChange` table: who, when, key, old value, new value, source (wizard,
  UI, import, rollback, env migration). Secret values are stored as
  "changed", never as content.
- Secrets are encrypted at rest with a key derived from `SECRET_KEY`.

Runtime: values are held in an in-memory cache loaded at boot and updated on
every save. Code never reads the database per request for a setting.

The existing `env` object stays as a thin facade whose attributes read from
the cache, so the 250 call sites keep working and can be migrated gradually.
`env.transcript.<message>` likewise reads message settings.

Scheduled jobs (daily summary, stale close, FAQ refresh, helper sync) are
rescheduled when the settings that drive them change.

### 2. What becomes a setting

- **Slack credentials:** bot token, user token, signing secret, client ID,
  client secret, app-level token (socket mode), app config refresh token.
- **Channels and people:** help, tickets, team, heartbeat, identity-help
  channels; maintainer.
- **Identity:** program name, app title.
- **Messages:** every field of the current `Transcript` model, plus strings
  that are hardcoded in handlers today (ephemeral errors, feedback modal text,
  button labels, daily summary wording, heartbeat text). The builder should
  sweep the code for user-visible strings and register them.
- **Feature switches:** AI ticket titles, AI category tagging, FAQ matching,
  event channel suggestion, ask-AI button, wait-time line, feedback prompt,
  daily summary, stale auto-close, crediting non-helpers, removal of
  thread-broadcast messages, first-time welcome, heartbeat messages, identity
  lookup (Flaron), audited deletion (Prometheus), public stats API, lobby and
  API keys, passthrough, message shortcuts, and each macro individually.
- **Numbers and schedules:** stale days, ask-AI minimum tickets, FAQ
  confidence, daily summary time, timezone and ticket cap, FAQ refresh
  interval, wait-time window.
- **AI:** provider base URL, API key, a model per task.
- **Integrations:** Flaron URL, Prometheus URL and key, uptime ping URL,
  OpenTelemetry endpoint and auth, log levels.
- **Passthrough:** target URL, what to forward.

Message placeholders are unified as `{name}` (for example `{user}`,
`{faq_link}`, `{help_channel}`, `{resolver}`, `{wait}`). The old `(user)`
form keeps working. Each message declares its placeholders, the editor shows
them as insertable chips, and saving a message with an unknown placeholder is
a validation error.

### 3. Environment variables that remain

| Variable | Why it cannot move |
| --- | --- |
| `DATABASE_URL` | Where the settings live. |
| `SECRET_KEY` | Encrypts secrets in the database and signs sessions. |
| `SETUP_PASSWORD` | Protects the setup wizard before any login exists, and the recovery and Slack-repair pages afterwards. |

`PORT` stays optional with default 3000. The public base URL is taken from the
request during setup and stored as a setting. Every other current variable
becomes a setting. Old variable names are still read once, for migration (see
section 11), and never again.

### 4. Boot and setup wizard

The app must start with an empty database and no Slack credentials. In that
state it serves only the setup wizard and the health endpoint.

Wizard steps:

1. Enter the setup password.
2. Connect Slack. Two paths:
   - **Automatic (preferred):** the owner pastes a Slack app configuration
     token. Nephthys creates the Slack app from a manifest generated with this
     instance's URLs, receives the client ID, client secret and signing
     secret, then sends the owner through Slack's install screen and receives
     the bot and user tokens. One paste, one click.
   - **Manual (fallback):** the wizard shows the generated manifest to copy,
     and fields to paste the five credentials.
   The Hack Club workspace may require admin approval to create or install
   apps, and the manifest API may behave differently there. The builder must
   verify the automatic path against the real workspace early. If it cannot
   work, ship the manual path only.
3. Pick channels from searchable dropdowns. The wizard offers to join the bot
   to each and flags any it cannot post in.
4. Choose a starting point: a preset, an import file, or blank defaults.
5. Review and finish. The person finishing becomes an admin. The bot connects
   to Slack in-process, with no restart.

After setup, changing tokens in the UI reconnects Slack in-process.

To make that possible, the Slack app no longer captures the token and signing
secret at import. The HTTP endpoint verifies the Slack signature itself against
the current signing secret, and the bot token is resolved per request from
settings. Socket mode remains available as a setting.

The generated manifest is the single source of truth for scopes, events,
shortcuts, the OAuth redirect URL and the request URLs. When a release needs a
manifest change, the Status page says so, and applies it automatically if a
config refresh token is stored, or shows the new manifest to paste otherwise.

### 5. Login and roles

- Sign in with Slack (OpenID Connect) using the bot app's client ID and
  secret. The result is a Slack user ID.
- Access requires membership of the team channel (the existing `helper` flag,
  synced as today) or admin.
- Admin sources, shown on the Users page with the reason for each:
  setup-runner, team channel creator, promoted in UI, and channel manager
  where the admin API is available to the stored user token. The UI states
  plainly whether channel-manager sync is working.
- An admin cannot remove the last admin.
- `SETUP_PASSWORD` also opens a recovery page that grants admin to a Slack ID,
  for the case where every admin is locked out.
- Sessions are signed cookies. All state-changing requests are CSRF-protected.
- The existing API keys and bearer-token API keep working. The lobby pages
  move under the new login.

### 6. The web UI

Layout: sidebar with sections, top bar with settings search and the signed-in
user. Light and dark themes. Usable on a phone.

```
+-------------+----------------------------------------------+
| Nephthys    |  [ search settings...            ]   @alex   |
|             +----------------------------------------------+
| Overview    |  Messages > New ticket                       |
| Messages    |                                              |
| Macros      |  Welcome (first-time poster)                 |
| Tags        |  +---------------------+ +----------------+  |
| Features    |  | hey {user}, welcome | | Slack preview  |  |
| AI          |  | ...                 | | rendered live  |  |
| Channels    |  +---------------------+ +----------------+  |
| Slack app   |  {user} {faq_link} {help_channel}            |
| Passthrough |  [Send test to me]  [Reset to default]       |
| Users       |                                   [ Save ]   |
| Export      |                                              |
| Import      |                                              |
| History     |                                              |
| Status      |                                              |
+-------------+----------------------------------------------+
```

Pages:

- **Overview:** connection state, ticket counts, anything needing attention.
- **Messages:** grouped by moment (new ticket, resolve, reopen, stale, FAQ,
  errors, feedback, daily summary). Editor with live Slack-style preview
  (mrkdwn, emoji, mentions, links, buttons), placeholder chips, "send test to
  me" as a DM, and reset to default.
- **Macros:** list with enable switch, drag to reorder, add, edit, delete.
  Fields: name, aliases, message, resolve ticket, run on closed, post as
  helper.
- **Tags:** team tags and category tags, with descriptions and subscribers.
- **Features:** every switch, grouped, each with a one-line explanation and
  its related numbers next to it. A switch that depends on something missing
  (for example an AI key) says so.
- **AI:** provider, key, model per task, and a "test" button.
- **Channels:** channel and user pickers, with bot-membership checks.
- **Slack app:** credentials (write-only, showing last four characters),
  manifest status, reconnect, socket mode.
- **Passthrough:** see section 9.
- **Users:** helpers and admins, with why each has their role; promote and
  demote.
- **Export / Import:** see section 8.
- **History:** every change, filterable, with a diff and "roll back this
  change".
- **Status:** Slack connection, missing scopes, channels the bot is not in,
  AI key validity, scheduled jobs and their next run, recent errors, recent
  log lines, and a "pause bot" switch that stops it reacting to new messages.

Admin-only pages and fields are hidden from helpers and enforced on the
server.

Front-end: Jinja templates, htmx and hand-written CSS and JavaScript, all
served from the app (no CDN).

### 7. Macros and presets

- Reply-style built-in macros (`faq`, `identity`, `fraud`, `shipwrights`,
  `hackatime`, `hii`) become ordinary rows in the macro table, editable and
  deletable like any other.
- Behaviour macros (`resolve`, `reopen`, `forward`, `threadrip`, `deleteop`,
  `tag`, `thread`, `stale`, daily stats) stay in code. Each gets an enable
  switch, editable aliases, and its text as message settings.
- The macro table gains: enabled, aliases, sort order.
- The 23 transcript classes are converted to preset files in the export file
  format and shipped as data. The Python classes are deleted once the
  migration in section 11 no longer needs them. A preset can be applied in
  the wizard or later from the Import page.

### 8. Export and import

Export screen: checkboxes per section (messages, macros, team tags, category
tags, feature switches and numbers, AI settings, channels and people,
integrations, passthrough, credentials). Channels and credentials are
unticked by default, since they differ per instance. Ticking credentials
requires a passphrase and encrypts that part of the file. The result is one
JSON file with a format version.

Import screen: upload a file or pick a preset, choose which of its sections to
apply, choose merge or replace for macros and tags, and see a diff of exactly
what will change before confirming. Unknown keys are listed and skipped.
Imports are recorded in History and can be rolled back.

### 9. Passthrough

Nephthys stays the Slack app's single request URL. For each incoming Slack
request:

- If Nephthys has a handler for it, Nephthys handles it.
- If not, and passthrough is on, the request is forwarded unchanged to the
  configured URL, including Slack's signature headers, so the owner's server
  can verify it with the same signing secret.
- For interactions (button clicks, shortcuts, slash commands, select menu
  options, modal submissions) the downstream response is relayed back to
  Slack, within Slack's three-second limit. On timeout or error Nephthys
  acknowledges with an empty response and records the failure.
- For events, Nephthys acknowledges immediately and forwards in the
  background.
- An option forwards a copy of all events, including ones Nephthys also
  handles, so the owner's code can react to the same messages.

The Passthrough page has the URL, the switches, a "send test request" button,
and a log of recent forwards with status and latency. The owner adds their
own scopes, commands and events through an "extra manifest" box on the Slack
app page, which is merged into the generated manifest.

Passthrough needs HTTP mode. In socket mode the page explains that it is
unavailable.

### 10. Message shortcuts

Two message shortcuts in the manifest: "Edit Nephthys message" and "Delete
Nephthys message". Available to helpers and admins; everyone else gets an
ephemeral refusal. They work only on messages posted by this bot.

- Edit opens a modal with the message text prefilled and saves with
  `chat.update`. For messages with buttons, the text is edited and the
  buttons are kept.
- Delete asks for confirmation, then deletes.

Both are recorded in History. The texts involved are message settings.

### 11. Upgrading existing instances

On first boot with an empty `Setting` table, if the old env vars are present,
Nephthys imports them: tokens, channels, flags, numbers, and every message
from the transcript class named by `PROGRAM`, resolved to its final text. The
maintainer becomes admin, setup is marked complete, and the wizard is skipped.
The instance must behave exactly as before. Existing macro rows for that
program are kept; built-in reply macros are added as rows with the transcript's
text.

After that, the Status page lists env vars that are now unused and safe to
delete. A missing `SECRET_KEY` on an upgraded instance falls back to the old
`SESSION_SECRET` if present, with a prominent warning; otherwise boot fails
with a clear message.

### 12. Orchard

- A Leaf template in the repo: Postgres database, deployment (one replica),
  ingress with TLS. Parameters: app name, domain, setup password. `SECRET_KEY`
  is an auto-generated secret parameter. `DATABASE_URL` comes from the
  database resource.
- A GitHub Actions workflow builds the image and pushes it to GitHub's
  container registry on pushes to main. The builder first checks whether a
  template deployment can build from a repo; if so, use that and omit the
  workflow.
- Migrations keep running in the entrypoint, so updating an instance is a
  restart.
- `docs/deployment.md` and `docs/configuration.md` are rewritten for Orchard
  and the web UI. The Coolify guide is removed.

### 13. Tests

Add pytest. Cover at least: registry validation, secret encryption, the
env-var migration (one test per transcript asserting the migrated messages
equal the class's output), placeholder rendering, export and import round
trip including encrypted credentials, role enforcement on every admin route,
passthrough routing and relay, and Slack signature verification.

## Resolved after review (designer's calls)

These settle gaps a reviewer found. They override anything above that
disagrees.

**Upgrades and lockout.**
- With no `SECRET_KEY` set, the bot runs in legacy mode: it reads the old env
  vars exactly as today and the web UI is off, with a log line saying how to
  turn it on. So every build step can merge to main without breaking live
  instances.
- Turning the web UI on for an existing instance is a one-time manual step
  that cannot be avoided: add `SECRET_KEY` and `SETUP_PASSWORD`, then open the
  Slack-repair page.
- The Slack-repair page is protected by `SETUP_PASSWORD` and always available.
  It takes the client ID and secret (and any other credential), and shows the
  manifest changes the existing Slack app needs (redirect URL, shortcuts,
  scopes). It is also the way back in after a bad credential save.
- `SESSION_SECRET` is not used as a fallback.

**Three sign-in tiers.** Any member of the Slack workspace can sign in. With
no role they see only the lobby and their own API keys, as today. Helpers and
admins get the settings UI.

**One role model.** Web admin is the existing `User.admin` flag. Existing
admin rows stay admin, shown as "existing admin". Who may create and edit tags
(in Slack and on the web alike) is a setting: admins only, or helpers too.
Upgraded instances start on admins only, as today; new instances start on
helpers too.

**User token.** The automatic install yields the token of whoever ran setup.
The Slack app page has an optional field to replace it with a workspace
admin's token. The Status page shows which features are degraded without one
(fallback deletion, some canvas and search reads).

**Passthrough rule.** A request is forwarded when Nephthys did not act on it:
- Interactions: forwarded when the action ID, callback ID, shortcut or
  command is not one Nephthys registers.
- Events: forwarded when Nephthys has no listener for the type, or its
  listener ignored the event (for example a message outside the help
  channel). Listeners report whether they acted.
- The copy-all option additionally forwards events Nephthys did act on.

**Scope of editable text (approved by the owner).** Editable: every message
to askers and helpers in threads, team-side text (tickets-channel posts, daily
summary wording), and the AI prompts, which sit under an "Advanced" group with
reset to default. Not editable: App Home interface labels, apart from the app
title.

**No per-program content in the codebase (owner's decision, overrides
sections 4, 7, 11 and 13 where they mention presets or transcripts).**
- All 23 transcript classes are deleted, along with the `PROGRAM` lookup.
- The codebase ships exactly one generic default template: the registry
  defaults. It names no program, and contains no program-specific channel IDs,
  user IDs or links. It is fully editable in the web UI.
- There are no presets. The wizard's starting point is the generic template
  or an import file.
- Program-specific built-in macros (`shipwrights`, `hackatime`, `fraud`,
  `identity`) are removed from code. `faq` and `hii` become ordinary seeded
  macro rows with generic text. Anyone who wants the others adds them as
  macros in the UI.
- Hardcoded Hack Club IDs elsewhere in defaults (identity channel, default
  owner, default FAQ link) become empty settings; features that need them
  stay quiet until they are set.
- Consequence for existing instances: the env-var migration still carries
  over tokens, channels, flags and numbers, but messages start from the
  generic template, not the old transcript. Legacy mode (no `SECRET_KEY`)
  likewise uses the generic template. The per-transcript migration tests are
  dropped.

## Suggested build order

Each step leaves a working bot.

1. Settings registry, storage, encryption, cache, `env` facade, env-var
   migration. No UI yet; existing instances run from the database.
2. Runtime-resolved Slack credentials and unconfigured boot.
3. Sign in with Slack, roles, UI shell, generated settings pages, History.
4. Messages editor with preview and test send. String sweep.
5. Macros and Tags pages, built-in macro migration, presets.
6. Setup wizard, generated manifest, automatic Slack app creation.
7. Export and Import.
8. Passthrough and message shortcuts.
9. Status page, pause switch, log viewer.
10. Orchard template, image publishing, docs.

## Left to the builder

- Table and column names, registry API shape, file layout.
- Visual design of the UI, within the layout above.
- Exact section grouping and wording of labels and help text.
- How the Slack preview renders mrkdwn (a reasonable subset is fine).
- Encryption primitives, provided secrets are authenticated-encrypted with a
  key derived from `SECRET_KEY`, and export credentials with a key derived
  from the passphrase.
- Whether to keep or drop the `program` column on macros after migration.
- How much of the `env` facade to replace with direct registry reads.
