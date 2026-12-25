from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        CREATE TABLE IF NOT EXISTS "planetalerts" (
    "login_reminder" BOOL NOT NULL,
    "login_reminder_hours" SMALLINT NOT NULL,
    "next_login_check" TIMESTAMPTZ,
    "login_check_failures" SMALLINT NOT NULL,
    "wishlist_enabled" BOOL NOT NULL,
    "wishlist" JSONB NOT NULL,
    "crops_enabled" BOOL NOT NULL,
    "crop_targets" JSONB NOT NULL,
    "crop_period_reminder" BOOL NOT NULL,
    "notified" JSONB NOT NULL,
    "account_id" INT NOT NULL PRIMARY KEY REFERENCES "hoyoaccount" ("id") ON DELETE CASCADE
);
        CREATE TABLE IF NOT EXISTS "planetcropprice" (
    "id" SERIAL NOT NULL PRIMARY KEY,
    "server" VARCHAR(32) NOT NULL,
    "price" INT NOT NULL,
    "star_code" VARCHAR(32) NOT NULL,
    "expires_at" TIMESTAMPTZ NOT NULL,
    "item_id" INT NOT NULL,
    "period_ends_at" TIMESTAMPTZ NOT NULL,
    "account_id" INT NOT NULL REFERENCES "hoyoaccount" ("id") ON DELETE CASCADE,
    CONSTRAINT "uid_planetcropp_account_6d7fa3" UNIQUE ("account_id", "item_id")
);
CREATE INDEX IF NOT EXISTS "idx_planetcropp_expires_808acc" ON "planetcropprice" ("expires_at");
        CREATE TABLE IF NOT EXISTS "planetshopstock" (
    "id" SERIAL NOT NULL PRIMARY KEY,
    "server" VARCHAR(32) NOT NULL,
    "price" INT NOT NULL,
    "star_code" VARCHAR(32) NOT NULL,
    "expires_at" TIMESTAMPTZ NOT NULL,
    "name" VARCHAR(128) NOT NULL,
    "account_id" INT NOT NULL REFERENCES "hoyoaccount" ("id") ON DELETE CASCADE,
    CONSTRAINT "uid_planetshops_account_758b08" UNIQUE ("account_id", "name")
);
CREATE INDEX IF NOT EXISTS "idx_planetshops_expires_89bf40" ON "planetshopstock" ("expires_at");
CREATE INDEX IF NOT EXISTS "idx_planetshops_name_392cdf" ON "planetshopstock" ("name");
        ALTER TABLE "hoyoaccount" ADD "next_market_time" TIMESTAMPTZ;
        ALTER TABLE "hoyoaccount" ADD "share_star_code" BOOL NOT NULL DEFAULT False;
        ALTER TABLE "hoyoaccount" ADD "collect_market" BOOL NOT NULL DEFAULT True;"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "hoyoaccount" DROP COLUMN "next_market_time";
        ALTER TABLE "hoyoaccount" DROP COLUMN "share_star_code";
        ALTER TABLE "hoyoaccount" DROP COLUMN "collect_market";
        DROP TABLE IF EXISTS "planetalerts";
        DROP TABLE IF EXISTS "planetshopstock";
        DROP TABLE IF EXISTS "planetcropprice";"""


MODELS_STATE = (
    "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"
)
