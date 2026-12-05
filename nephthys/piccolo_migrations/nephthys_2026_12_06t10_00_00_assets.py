from nephthys.database.raw_migration import raw_migration

ID = "2026-12-06T10:00:00:000000"
VERSION = "1.35.0"
DESCRIPTION = "Uploaded files (the bot's logo)"


async def forwards():
    return raw_migration(
        migration_id=ID,
        app_name="nephthys",
        description=DESCRIPTION,
        forwards="""
CREATE TABLE IF NOT EXISTS "Asset" (
  "name" TEXT PRIMARY KEY NOT NULL,
  "contentType" TEXT NOT NULL,
  "data" BYTEA NOT NULL,
  "updatedAt" TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
""",
        backwards="""
DROP TABLE IF EXISTS "Asset";
""",
    )
