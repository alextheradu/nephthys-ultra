# Filling placeholders into messages.
#
# Messages use `{name}` placeholders. Some are filled from other settings
# (`{help_channel}`, `{faq_link}`, ...), the rest by the code that sends the
# message. `(user)` is the older spelling of `{user}` and still works.
from typing import Any

from nephthys.config.registry import GLOBAL_PLACEHOLDERS
from nephthys.config.registry import PLACEHOLDER_RE
from nephthys.config.store import settings


class Message(str):
    """A message whose `.format()` only replaces the placeholders it is given.

    Plain `str.format` raises on stray braces or unknown names; a message
    edited in the web UI must never be able to crash the code that sends it."""

    def format(self, *args: Any, **kwargs: Any) -> "Message":  # type: ignore[override]
        def replace(match):
            name = match.group(1)
            return str(kwargs[name]) if name in kwargs else match.group(0)

        return Message(PLACEHOLDER_RE.sub(replace, self))


def global_values() -> dict[str, str]:
    return {name: str(settings.get(key)) for name, key in GLOBAL_PLACEHOLDERS.items()}


def render(template: str, **values: Any) -> Message:
    """Fill in the setting-backed placeholders, then any values given."""
    text = Message(template).format(**global_values())
    # Call sites written before `{user}` existed replace "(user)" themselves
    text = Message(text.replace("{user}", "(user)"))
    if "user" in values:
        text = Message(text.replace("(user)", str(values.pop("user"))))
    return text.format(**values) if values else text


def message(name: str, **values: Any) -> Message:
    """The configured message `msg.<name>`, with placeholders filled in."""
    return render(settings.get(f"msg.{name}"), **values)
