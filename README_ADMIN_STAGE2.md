# Aurora Bot — Admin panel stage 2

This intermediate build extends the owner-only `/adminplus` panel.

## Added in this stage
- Player profile actions now include an explicit VIP removal flow with a confirmation button.
- Economy catalog entries have a detail screen showing purchase price, sale price and visibility.
- Owner can edit the catalog sale price.
- Owner can hide/show a catalog entry by toggling `economy_catalog.active`; the row and its historical references are not deleted.
- All added mutation paths check `OWNER_ID` and write an action to the existing log.

## Scope and limitations
- Existing automatic chat protection and moderation modules were not edited.
- This is not completion of the full admin-panel specification. Player inventory mutation, VIP package configuration, provider/payment workflows and additional economy controls remain for later stages.
- Static Python syntax/AST checks passed. Runtime/Telegram integration tests were not run in this build because `aiogram` and `aiosqlite` are not installed in the build environment.
