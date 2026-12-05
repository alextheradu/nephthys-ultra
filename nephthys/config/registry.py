# The settings registry. Every setting is declared once (in definitions.py);
# the web UI, validation, export/import and the env-var migration are all derived
# from these declarations.
import re
from dataclasses import dataclass
from dataclasses import field
from typing import Any
from typing import Callable
from urllib.parse import urlparse

TYPES = {
    "str",
    "text",
    "message",
    "bool",
    "int",
    "float",
    "choice",
    "channel",
    "user",
    "url",
    "secret",
    "json",
}

# Placeholders every message may use; they are filled in from other settings.
GLOBAL_PLACEHOLDERS: dict[str, str] = {
    "faq_link": "msg.faq_link",
    "help_channel": "channels.help",
    "ticket_channel": "channels.tickets",
    "team_channel": "channels.team",
    "identity_channel": "channels.identity",
    "owner": "people.maintainer",
    "program_name": "general.program_name",
    "app_title": "general.app_title",
}

PLACEHOLDER_RE = re.compile(r"\{([a-z_][a-z0-9_]*)\}")
SLACK_ID_RE = re.compile(r"^[A-Z][A-Z0-9]{2,}$")


@dataclass(frozen=True)
class Section:
    id: str
    title: str
    description: str = ""
    admin_only: bool = True
    # Sections sharing a page are rendered together under that page
    page: str = "settings"
    # Which part of an export file the section belongs to
    export_group: str = "features"
    hidden: bool = False


@dataclass(frozen=True)
class SettingDef:
    key: str
    type: str
    default: Any
    section: str
    label: str
    help: str = ""
    # Placeholders filled in by the code that sends the message
    placeholders: tuple[str, ...] = ()
    choices: tuple[str, ...] = ()
    # Old environment variable names, read once when migrating an instance
    env_vars: tuple[str, ...] = ()
    # Attribute name on the legacy `env` object
    attr: str | None = None
    minimum: float | None = None
    maximum: float | None = None
    # Shown under a collapsed "Advanced" heading
    advanced: bool = False
    # Key of a boolean setting this one only matters for
    depends_on: str | None = None
    validate: Callable[[Any], None] | None = field(default=None, compare=False)

    @property
    def secret(self) -> bool:
        return self.type == "secret"

    def allowed_placeholders(self) -> set[str]:
        if self.type != "message":
            return set()
        return set(self.placeholders) | set(GLOBAL_PLACEHOLDERS) | {"user"}


SECTIONS: dict[str, Section] = {}
REGISTRY: dict[str, SettingDef] = {}
_ATTRS: dict[str, str] = {}


def add_section(section: Section) -> Section:
    if section.id in SECTIONS:
        raise ValueError(f"Duplicate settings section {section.id}")
    SECTIONS[section.id] = section
    return section


def register(defn: SettingDef) -> SettingDef:
    if defn.type not in TYPES:
        raise ValueError(f"Unknown setting type {defn.type} for {defn.key}")
    if defn.key in REGISTRY:
        raise ValueError(f"Duplicate setting {defn.key}")
    if defn.section not in SECTIONS:
        raise ValueError(f"Unknown section {defn.section} for {defn.key}")
    if defn.type == "choice" and defn.default not in defn.choices:
        raise ValueError(f"Default of {defn.key} is not one of its choices")
    REGISTRY[defn.key] = defn
    if defn.attr:
        if defn.attr in _ATTRS:
            raise ValueError(f"Duplicate env attribute {defn.attr}")
        _ATTRS[defn.attr] = defn.key
    return defn


def get_def(key: str) -> SettingDef:
    return REGISTRY[key]


def key_for_attr(attr: str) -> str | None:
    return _ATTRS.get(attr)


def is_admin_only(defn: SettingDef) -> bool:
    return SECTIONS[defn.section].admin_only


class SettingError(ValueError):
    """A value that cannot be stored for a setting. The message is shown to the user."""


_TRUE = {"1", "true", "t", "yes", "y", "on"}
_FALSE = {"0", "false", "f", "no", "n", "off", ""}


def unknown_placeholders(text: str, allowed: set[str]) -> set[str]:
    return {name for name in PLACEHOLDER_RE.findall(text) if name not in allowed}


def coerce(defn: SettingDef, raw: Any) -> Any:
    """Turn a form value, an env var or an imported value into the stored value.

    Raises SettingError with a message fit to show next to the field."""
    t = defn.type
    if raw is None:
        return defn.default
    if t == "bool":
        if isinstance(raw, bool):
            return raw
        text = str(raw).strip().lower()
        if text in _TRUE:
            return True
        if text in _FALSE:
            return False
        raise SettingError("Must be on or off")
    if t in ("int", "float"):
        try:
            if isinstance(raw, bool):
                raise ValueError
            number = int(str(raw).strip()) if t == "int" else float(str(raw).strip())
        except ValueError:
            raise SettingError(
                "Must be a whole number" if t == "int" else "Must be a number"
            )
        if number != number or number in (float("inf"), float("-inf")):
            raise SettingError("Must be a number")
        if defn.minimum is not None and number < defn.minimum:
            raise SettingError(f"Must be at least {defn.minimum:g}")
        if defn.maximum is not None and number > defn.maximum:
            raise SettingError(f"Must be at most {defn.maximum:g}")
        value: Any = number
    elif t == "json":
        value = raw
    else:
        if not isinstance(raw, str):
            raise SettingError("Must be text")
        # Browsers send CRLF from textareas; Slack wants plain newlines
        value = raw.replace("\r\n", "\n")
        if t not in ("message", "text"):
            value = value.strip()
        if "\x00" in value:
            raise SettingError("Contains an invalid character")
        if len(value) > 20000:
            raise SettingError("Too long (20,000 characters at most)")
        if t == "choice" and value not in defn.choices:
            raise SettingError(f"Must be one of: {', '.join(defn.choices)}")
        if t in ("channel", "user") and value and not SLACK_ID_RE.match(value):
            raise SettingError("Not a valid Slack ID")
        if t == "url" and value:
            parsed = urlparse(value)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise SettingError("Must be a full http(s):// URL")
            value = value.rstrip("/")
        if t == "message":
            unknown = unknown_placeholders(value, defn.allowed_placeholders())
            if unknown:
                names = ", ".join("{" + n + "}" for n in sorted(unknown))
                raise SettingError(f"Unknown placeholder: {names}")
    if defn.validate:
        try:
            defn.validate(value)
        except SettingError:
            raise
        except ValueError as e:
            raise SettingError(str(e))
    return value
