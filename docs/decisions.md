# Decisions

What was decided, when and why, newest first. The pull request has the details.

- **2026-12-28 – Failure alerts are optional and send no card or price data.** Without `healthcheckUrl`, nothing changes. (PR 3)
- **2026-12-19 – Price confidence is a separate view.** The raw prices are never changed. (PR 2)
- **2026-12-19 – Each run uses the newest version of the checklist workbook.** A new version needs no settings change. (PR 1)
- **2026-11-24 – Sealed products have their own tables.** Card matching and collection values are not affected by them. (commit "Move scripts to src/ and add sealed product tracking")
- **2026-11-02 – The checklist workbook is only read, never changed.** Its macros and version upgrades keep working, and prices go in a separate workbook. (commit "Add DB load, collection matching and price-history backfill")
- **2026-11-02 – Keep every price, every day.** The tables mirror TCGplayer's API and can be reshaped for an app later. (same commit)
