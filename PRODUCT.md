# Product

register: product

## Product purpose

Nephthys is a Slack help-desk bot for Hack Club programs: every question in a
help channel becomes a ticket. This repo's web UI is where the bot is set up and
configured: messages, macros, tags, features, credentials. It replaces editing
code and environment variables.

## Users

- **Admins**: the Hack Clubber running a program's support, often a teenager,
  setting the bot up once and tweaking it now and then. Comfortable with Slack,
  not necessarily with deployment tools.
- **Helpers**: members of the support team channel, who edit messages, macros
  and tags between answering questions.

They arrive with a task (change this message, add that macro, find out why the
bot is quiet) and want to leave again.

## Brand and tone

Hack Club's design system (design.hackclub.com): Phantom Sans, Zarathustra for
page titles, Hack Club red as the one accent, pill controls, 16px cards. Copy is
plain, short and friendly, never corporate. Always written "Hack Club".

## Principles

- Nothing should need a redeploy, a code edit or an environment variable.
- Changes apply live, say so, and can be rolled back.
- Secrets are write-only.
- Show what a message will look like in Slack before it is saved.
- The tool gets out of the way: familiar settings patterns over invention.

## Anti-references

- A raw database table editor.
- Generic SaaS dashboards: big-number stat cards, gradient accents, decoration
  that says nothing about the bot.
