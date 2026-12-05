from typing import Any

from piccolo.table import Table


def named(table: type[Table], records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows from `Table.select()`, keyed by attribute name.

    Piccolo keys select results by database column name ("sortOrder"); the rest
    of the code, and the templates, use the Python names ("sort_order")."""
    names = {c._meta.db_column_name: c._meta.name for c in table._meta.columns}
    return [{names.get(k, k): v for k, v in record.items()} for record in records]


def named_one(
    table: type[Table], record: dict[str, Any] | None
) -> dict[str, Any] | None:
    return named(table, [record])[0] if record else None
