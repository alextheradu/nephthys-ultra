from nephthys.database.raw_migration import raw_migration

ID = "2026-12-05T12:00:00:000000"
VERSION = "1.35.0"
DESCRIPTION = "Settings, change history, passthrough log, macro and admin columns"


async def forwards():
    return raw_migration(
        migration_id=ID,
        app_name="nephthys",
        description=DESCRIPTION,
        forwards="""
CREATE TABLE IF NOT EXISTS "Setting" (
  "key" TEXT PRIMARY KEY NOT NULL,
  "value" TEXT NOT NULL,
  "updatedAt" TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
  "updatedById" INTEGER REFERENCES "User" ("id") ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS "ConfigChange" (
  "id" SERIAL PRIMARY KEY UNIQUE NOT NULL,
  "key" TEXT NOT NULL,
  "oldValue" TEXT,
  "newValue" TEXT,
  "userId" INTEGER REFERENCES "User" ("id") ON DELETE SET NULL,
  "source" TEXT NOT NULL DEFAULT 'ui',
  "createdAt" TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS "ConfigChange_createdAt" ON "ConfigChange" ("createdAt" DESC);
CREATE TABLE IF NOT EXISTS "PassthroughLog" (
  "id" SERIAL PRIMARY KEY UNIQUE NOT NULL,
  "kind" TEXT NOT NULL,
  "identifier" TEXT NOT NULL DEFAULT '',
  "status" INTEGER,
  "error" TEXT,
  "durationMs" INTEGER NOT NULL DEFAULT 0,
  "createdAt" TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
ALTER TABLE "Macro" ADD COLUMN IF NOT EXISTS "enabled" BOOLEAN NOT NULL DEFAULT true;
ALTER TABLE "Macro" ADD COLUMN IF NOT EXISTS "aliases" TEXT NOT NULL DEFAULT '';
ALTER TABLE "Macro" ADD COLUMN IF NOT EXISTS "sortOrder" INTEGER NOT NULL DEFAULT 0;
ALTER TABLE "User" ADD COLUMN IF NOT EXISTS "adminSource" TEXT;
UPDATE "User" SET "adminSource" = 'existing' WHERE "admin" = true AND "adminSource" IS NULL;
""",
        backwards="""
DROP TABLE IF EXISTS "PassthroughLog";
DROP TABLE IF EXISTS "ConfigChange";
DROP TABLE IF EXISTS "Setting";
ALTER TABLE "Macro" DROP COLUMN IF EXISTS "enabled";
ALTER TABLE "Macro" DROP COLUMN IF EXISTS "aliases";
ALTER TABLE "Macro" DROP COLUMN IF EXISTS "sortOrder";
ALTER TABLE "User" DROP COLUMN IF EXISTS "adminSource";
""",
    )
