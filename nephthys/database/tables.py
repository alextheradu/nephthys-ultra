from piccolo.columns import Boolean
from piccolo.columns import Bytea
from piccolo.columns import ForeignKey
from piccolo.columns import Integer
from piccolo.columns import LazyTableReference
from piccolo.columns import M2M
from piccolo.columns import OnDelete
from piccolo.columns import OnUpdate
from piccolo.columns import Serial
from piccolo.columns import Text
from piccolo.columns import Timestamptz
from piccolo.columns import Varchar
from piccolo.columns.defaults.timestamptz import TimestamptzNow
from piccolo.table import Table

from nephthys.database.enums import FeedbackRatingColumn
from nephthys.database.enums import TicketStatus
from nephthys.database.enums import TicketStatusColumn
from nephthys.database.enums import UserType
from nephthys.database.enums import UserTypeColumn


def table_ref(table: str) -> LazyTableReference:
    """Shorthand for the LazyTableReference constructor."""
    return LazyTableReference(table, module_path=__name__)


class User(Table, tablename="User"):
    id = Serial(primary_key=True, unique=True)
    slack_id = Text(db_column_name="slackId", unique=True)
    username = Text(null=True)
    admin = Boolean(default=False)
    helper = Boolean(default=False)
    # Why this user is an admin: "setup", "maintainer", "promoted", "channel creator",
    # "channel manager" or "existing". Null for non-admins.
    admin_source = Text(null=True, db_column_name="adminSource")
    app_home_last_view = Text(null=True, db_column_name="appHomeLastView")

    team_tag_subscriptions = M2M(table_ref("UserTagSubscription"))

    created_at = Timestamptz(default=TimestamptzNow(), db_column_name="createdAt")


class Ticket(Table, tablename="Ticket"):
    id = Serial(primary_key=True, unique=True)
    title = Text(null=True)
    description = Text()
    status = TicketStatusColumn(default=TicketStatus.OPEN)

    msg_ts = Text(db_column_name="msgTs", unique=True)
    ticket_ts = Text(db_column_name="ticketTs", unique=True)

    last_msg_at = Timestamptz(default=TimestamptzNow(), db_column_name="lastMsgAt")
    last_msg_by = UserTypeColumn(default=UserType.AUTHOR, db_column_name="lastMsgBy")

    opened_by = ForeignKey(
        references=User,
        db_column_name="openedById",
        on_delete=OnDelete.restrict,
        on_update=OnUpdate.cascade,
    )
    reopened_by = ForeignKey(
        references=User,
        db_column_name="reopenedById",
        null=True,
        on_delete=OnDelete.set_null,
        on_update=OnUpdate.cascade,
    )
    closed_by = ForeignKey(
        references=User,
        db_column_name="closedById",
        null=True,
        on_delete=OnDelete.set_null,
        on_update=OnUpdate.cascade,
    )
    assigned_to = ForeignKey(
        references=User,
        db_column_name="assignedToId",
        null=True,
        on_delete=OnDelete.set_null,
        on_update=OnUpdate.cascade,
    )

    assigned_at = Timestamptz(null=True, db_column_name="assignedAt")
    first_reply_at = Timestamptz(null=True, db_column_name="firstReplyAt")
    closed_at = Timestamptz(null=True, db_column_name="closedAt")
    reopened_at = Timestamptz(null=True, db_column_name="reopenedAt")

    team_tags = M2M(table_ref("TagsOnTickets"))
    question_tag = ForeignKey(
        references="QuestionTag",
        db_column_name="questionTagId",
        null=True,
        on_delete=OnDelete.set_null,
        on_update=OnUpdate.cascade,
    )
    category_tag = ForeignKey(
        references="CategoryTag",
        db_column_name="categoryTagId",
        null=True,
        on_delete=OnDelete.set_null,
        on_update=OnUpdate.cascade,
    )
    created_at = Timestamptz(default=TimestamptzNow(), db_column_name="createdAt")


class QuestionTag(Table, tablename="QuestionTag"):
    id = Serial(primary_key=True, unique=True)
    label = Text(unique=True)
    created_at = Timestamptz(default=TimestamptzNow(), db_column_name="createdAt")


class TeamTag(Table, tablename="Tag"):
    id = Serial(primary_key=True, unique=True)
    name = Text(unique=True)
    created_at = Timestamptz(default=TimestamptzNow(), db_column_name="createdAt")

    tag_subscriptions = M2M(table_ref("UserTagSubscription"))
    tickets = M2M(table_ref("TagsOnTickets"))


class CategoryTag(Table, tablename="CategoryTag"):
    id = Serial(primary_key=True, unique=True)
    name = Text(unique=True)
    slug = Text(unique=True)
    description = Text(null=True)
    created_by = ForeignKey(references=User, db_column_name="createdById", null=True)
    created_at = Timestamptz(default=TimestamptzNow(), db_column_name="createdAt")


class BotMessage(Table, tablename="BotMessage"):
    id = Serial(primary_key=True, unique=True)
    ts = Text()
    channel_id = Text(db_column_name="channelId")
    ticket = ForeignKey(
        references=Ticket, db_column_name="ticketId", on_delete=OnDelete.cascade
    )
    # Unimplemented: ts + channel_id should be unique together


class TagsOnTickets(Table, tablename="tags_on_tickets"):
    ticket = ForeignKey(
        references=Ticket,
        db_column_name="ticketId",
        primary_key=True,
        on_delete=OnDelete.cascade,
    )
    tag = ForeignKey(
        references=TeamTag,
        db_column_name="tagId",
        primary_key=True,
        on_delete=OnDelete.cascade,
    )
    assigned_at = Timestamptz(default=TimestamptzNow(), db_column_name="assignedAt")


class UserTagSubscription(Table, tablename="user_tag_subscriptions"):
    user = ForeignKey(
        references=User,
        db_column_name="userId",
        primary_key=True,
        on_delete=OnDelete.cascade,
    )
    tag = ForeignKey(
        references=TeamTag,
        db_column_name="tagId",
        primary_key=True,
        on_delete=OnDelete.cascade,
    )
    subscribed_at = Timestamptz(default=TimestamptzNow(), db_column_name="subscribedAt")


class Feedback(Table, tablename="Feedback"):
    id = Serial(primary_key=True, unique=True)
    ticket = ForeignKey(
        references=Ticket,
        db_column_name="ticketId",
    )
    created_by = ForeignKey(
        references=User,
        db_column_name="createdById",
    )
    rating = FeedbackRatingColumn()
    text = Varchar(null=True, length=32000)
    created_at = Timestamptz(default=TimestamptzNow(), db_column_name="createdAt")


class Macro(Table, tablename="Macro"):
    id = Serial(primary_key=True, unique=True)
    name = Text()
    message = Text()
    resolve_ticket = Boolean(default=True, db_column_name="resolveTicket")
    can_run_on_closed = Boolean(default=False, db_column_name="canRunOnClosed")
    post_as_helper = Boolean(default=False, db_column_name="postAsHelper")
    program = Text(null=True)
    enabled = Boolean(default=True)
    # Other names the macro answers to, separated by spaces
    aliases = Text(default="")
    sort_order = Integer(default=0, db_column_name="sortOrder")
    created_at = Timestamptz(default=TimestamptzNow(), db_column_name="createdAt")


class APIKey(Table, tablename="api_key"):
    id = Serial(primary_key=True, unique=True)
    user = ForeignKey(
        references=User,
        db_column_name="user_id",
    )
    label = Text()
    api_key_hash = Bytea(unique=True)
    api_key_censored = Text()
    created_at = Timestamptz(default=TimestamptzNow())


class Setting(Table, tablename="Setting"):
    """One configured setting. Values are JSON; secrets are encrypted first."""

    key = Text(primary_key=True)
    value = Text()
    updated_at = Timestamptz(default=TimestamptzNow(), db_column_name="updatedAt")
    updated_by = ForeignKey(
        references=User,
        db_column_name="updatedById",
        null=True,
        on_delete=OnDelete.set_null,
    )


class ConfigChange(Table, tablename="ConfigChange"):
    """The history of configuration changes. Secret values are never stored here."""

    id = Serial(primary_key=True, unique=True)
    # A setting key, or "macro:<name>", "tag:<name>", "user:<slack id>", "message:<ts>"
    key = Text()
    old_value = Text(null=True, db_column_name="oldValue")
    new_value = Text(null=True, db_column_name="newValue")
    user = ForeignKey(
        references=User,
        db_column_name="userId",
        null=True,
        on_delete=OnDelete.set_null,
    )
    source = Text(default="ui")
    created_at = Timestamptz(default=TimestamptzNow(), db_column_name="createdAt")


class PassthroughLog(Table, tablename="PassthroughLog"):
    """Recent requests forwarded to the passthrough URL."""

    id = Serial(primary_key=True, unique=True)
    kind = Text()
    identifier = Text(default="")
    status = Integer(null=True)
    error = Text(null=True)
    duration_ms = Integer(default=0, db_column_name="durationMs")
    created_at = Timestamptz(default=TimestamptzNow(), db_column_name="createdAt")


class Asset(Table, tablename="Asset"):
    """A file uploaded through the web UI, such as the bot's logo."""

    name = Text(primary_key=True)
    content_type = Text(db_column_name="contentType")
    data = Bytea()
    updated_at = Timestamptz(default=TimestamptzNow(), db_column_name="updatedAt")
