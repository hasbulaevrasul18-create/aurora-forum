# Aurora Bot v16 Complete

## Added in this pass

- Existing architecture/routers/FSM/inline UX preserved.
- Persistent DB schema extensions for catalog/property/business/vehicle/clan/season/moderation/referrals/fraud review.
- Compact inline admin panel `🧩 Полное управление`.
- Button-driven issuance for coins, donate currency, XP, level, cases/keys, items, cars, houses and businesses.
- Two-sided secure trade with per-side item lists, coin offers, lock and double confirmation, atomic finalize and history.
- Expanded property/business/vehicle metadata tables.
- Expanded catalog with additional houses, vehicles, aircraft/special vehicles and businesses.
- Moderation middleware with configurable deletion rules for links, phones, profanity, caps, media, documents, GIFs, stickers and forwards; admins/whitelist are exempt.
- Moderation audit log.
- Referral link persistence.
- Health diagnostics.

## Database

The existing SQLite/aiosqlite database remains the compatibility default. New tables use `CREATE TABLE IF NOT EXISTS` and do not clear existing data.

The project already contains the Turso migration utility. A real production switch to Turso must be performed against a staging copy with the real `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN`, followed by application-level smoke tests.

## Important

No live credentials or database are included in this archive.
