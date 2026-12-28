# TCGplayer Pokémon Prices – Generations 1–10

Downloads current TCGplayer market prices for every card in Pokémon TCG Generations 1–10 – every main set from Base Set (1999) through the Mega Evolution series, plus Black Star promos and special sets such as POP Series, Radiant Collections, Shiny Vaults and Trainer Galleries, and by default every other English Pokémon set TCGplayer lists (deck and blister exclusives, World Championship decks, McDonald's promos, trainer kits, Rumble, prize packs and so on) – and saves them to a single CSV, sorted by generation, set (in release order), edition (1st Edition → Shadowless → Unlimited, for Wizards of the Coast sets), then card number.

## Setup

1. Install Python 3 (no extra packages needed for the download script).
2. Copy `.env.example` to `.env` and add your TCGplayer API keys:
   ```
   publicKey = your-public-key
   privateKey = your-private-key
   ```
   `.env` is listed in `.gitignore`, so your keys are never committed.

## Usage

**From VS Code:** open `src/tcg_set_prices.py` and click **▶ Run**.

**From a notebook:** in a cell in the same folder, run:
```python
%run src/tcg_set_prices.py
```

Output is written to `data/prices/gen1-10_prices_<date>.csv`. The `data/` folder is created automatically and is git-ignored:

| Folder | Contents |
|---|---|
| `data/prices/` | the daily prices CSVs |
| `data/checklist/` | your checklist workbooks (`PokemonTCG_v*.xlsm` and `PokemonTCG_Dupes_v*.xlsm`, current and future versions) |
| `data/reports/` | `Collection Prices.xlsx`, `collection_matches.csv` and `duplicates_matches.csv` |

`.tcg_cache/`, `.tcg_token.json` and `run_log.txt` stay in the project folder.

To view the most valuable cards from the latest run (requires pandas):
```python
import pandas as pd, glob, os
df = pd.read_csv(max(glob.glob("data/prices/*_prices_*.csv"), key=os.path.getmtime))
df.sort_values("marketPrice", ascending=False).head(20)
```

## Database (optional)

Each run can also load into PostgreSQL – set up for [Supabase](https://supabase.com), but any PostgreSQL 15+ works. The data goes into a `tcgplayer` schema that mirrors TCGplayer's API (sets, cards, printings, daily prices and a log of each run), so it can be reshaped into an app-specific design later. Every price is kept, every day.

1. In Supabase, open **SQL Editor**, paste in `schema.sql` and click **Run** (once).
2. Install the PostgreSQL driver: `python -m pip install -r requirements.txt`
3. In Supabase, click **Connect**, copy the **Session pooler** connection string, put your database password in it, and add it to `.env`:
   ```
   databaseUrl = postgresql://postgres.yourproject:your-password@aws-0-us-west-1.pooler.supabase.com:5432/postgres
   ```

The next run writes the CSV as usual, then loads the database. Each load is all-or-nothing: if anything fails, the database is left as it was, the CSV is still saved, and the failure is recorded in `tcgplayer.import_runs`. Re-running on the same day overwrites that day's prices.

Useful starting points:
- `tcgplayer.current_prices` – the latest day's prices with set, card, printing and edition in one view
- `tcgplayer.import_runs` – one row per run, with status and row counts

## Condition prices

Besides the product-level prices, each run downloads a price for every card in each condition (Near Mint, Lightly Played, Moderately Played, Heavily Played, Damaged): market, low, lowest listing, lowest shipping and direct low. Conditions with no price data that day are left out. They go to `data/prices/gen1-10_conditions_<date>.csv` and, with a database, to `tcgplayer.sku_prices` (run `sku_schema.sql` once first). Useful starting points:
- `tcgplayer.current_sku_prices` – the latest day's condition prices with set, card, printing and condition in one view
- `tcgplayer.current_sku_price_confidence` – the same day's prices rated High, Medium or Low, with the reasons (out of order, stale, volatile, sparse, wide gap) and a `capped_price` that never exceeds a better condition's. Filter by `product_id` where you can
- `tcgplayer.sku_prices` – the history, one row per SKU per day

**One-time setup:** TCGplayer lists each card's SKUs one card at a time, so build the SKU list once with `python src/tcg_set_prices.py --sku-catalog` (about 30,000 calls, roughly 1.5–2 hours; safe to stop and restart). Until it finishes, daily runs add up to 3,000 cards each, and only cards with a known SKU list get condition prices. Turn the feature off with `INCLUDE_CONDITION_PRICES = False` at the top of `tcg_set_prices.py`.

## Sealed products

Booster boxes, packs, theme decks, tins and similar are saved too, apart from the cards. Each run writes `data/prices/gen1-10_sealed_<date>.csv` and, with a database, loads `tcgplayer.sealed_products` and `tcgplayer.sealed_prices` (run `sealed_schema.sql` once first; it's safe to repeat). Start with the view `tcgplayer.current_sealed_prices`, which shows the latest day's prices with the set spelled out. Earlier history (back to 2024-02-08) comes from TCGCSV's archive with `python src/backfill_sealed.py` (safe to stop and restart; `--dry-run` counts without writing). To track sealed products you own, put a quantity per product in `collection.sealed_holdings` (the view `collection.owned_sealed` values them at the latest price). Turn it off with `INCLUDE_SEALED_PRODUCTS = False` at the top of `tcg_set_prices.py`.

## Your collection (optional)

If you track your cards in MasterEmerald's Pokémon TCG checklist workbook (e.g. `PokemonTCG_v11.2.xlsm`), each run can also price your collection. Add the workbook's location to `.env`:
```
workbookPath = C:\Users\you\tcgplayer-prices\data\checklist\PokemonTCG_v11.2.xlsm
```
Keeping the workbook in `data/checklist/` is suggested, but any location works. Each run uses the highest version of `PokemonTCG_v*.xlsm` (and `PokemonTCG_Dupes_v*.xlsm`) in the folder of the configured path, or in `data/checklist/` if no path is set, so a new version needs no `.env` change.
The workbook is only read, never changed – so it keeps working with the checklist's own macros and version upgrades. Each run then:

- matches every card on every checklist tab to its TCGplayer product and printing (1st Edition, Shadowless, Unlimited, Reverse Holo, Poké Ball / Master Ball patterns, …)
- writes **`data/reports/Collection Prices.xlsx`** – a companion workbook with the same tabs as your checklist, showing what you own next to each card's price, plus **Summary** (total value, by generation and by tab), **Top Cards**, **All Cards** and **Needs Review**
- writes `data/reports/collection_matches.csv` – the full match table, one row per card × variant
- if `databaseUrl` is set, loads the `collection` schema (run `collection_schema.sql` once first): `checklist_cards`, `card_matches`, `holdings`, `holdings_history` (every change, by day) and `valuations` (daily totals), plus the `owned_cards` view

**Duplicates (optional):** if you keep a second checklist for extra copies, add its location as `dupesWorkbookPath` in `.env`. It's read the same way and valued separately: the run prints the duplicates' value, writes `data/reports/duplicates_matches.csv`, and prints how many duplicates have no record of that card in your unique checklist (the list itself comes from the database, below). With a database, it loads the `dupe_*` tables in the `collection` schema (re-run `collection_schema.sql` once to create them), including `dupe_valuations` and the view `duplicate_cards` and the function `duplicates_without_unique()` (run it ad hoc with `select * from collection.duplicates_without_unique();`).

To redo just this step – for example after editing the files below – run `python src/collection.py`. It uses the TCGplayer data cached by the last download and the newest CSV in `data/prices/`, so nothing is downloaded.

**Match confidence.** Each match is rated *high* (number and name agree), *medium*, *low* (best guess), *approximate* (only the regular card from the card's own set was found – e.g. a stamped or store-exclusive version) or *unmatched*. The headline value counts high, medium and manual matches only; low and approximate ones are shown separately in grey.

**Fixing matches** – two CSV files, editable in Excel:
- `set_mapping.csv` – which TCGplayer set(s) each checklist tab corresponds to, and whether cards may fall back to their own set. Add a row when the checklist gains a new tab.
- `match_overrides.csv` – per-card corrections. Fill in `checklist_tab`, `name` and `number` exactly as in the checklist, the `variant` column header (or leave it blank for all variants), and either a `tcgplayer_product_id` (from the TCGplayer URL or `All Cards`) or `none` if the card isn't on TCGplayer. `tcgplayer_printing` is optional.

## Failure alerts (optional)

[Healthchecks.io](https://healthchecks.io) can email you when a scheduled run fails or never happens.

1. Create a check with a cron schedule that matches your task (for 5 AM daily, `0 5 * * *` in your time zone) and a grace time of about an hour.
2. Add its ping URL to `.env`, and keep it private:
   ```
   healthcheckUrl = https://hc-ping.com/your-check-id
   ```

Each run pings the URL when everything succeeds, and `<url>/fail` when any step fails, including sealed or condition prices, which don't stop the run. If no ping arrives in time (laptop off, task didn't start, run hung), Healthchecks alerts you. The ping sends no card or price data.

## CSV columns

| Column | Description |
|---|---|
| `generation` | 1–10 (10 = Mega Evolution series); 0 = sets spanning many generations (e.g. Jumbo Cards) or with no usable release date |
| `set` | TCGplayer set name |
| `edition` | 1st Edition, Shadowless, or Unlimited (blank for Gen 3–10 sets, which had no editions) |
| `productId` | TCGplayer product ID |
| `name`, `number`, `rarity` | Card details |
| `printing` | TCGplayer printing, e.g. "1st Edition Holofoil", "Reverse Holofoil" |
| `marketPrice`, `lowPrice`, `midPrice`, `highPrice`, `directLowPrice` | Prices in USD |
| `url` | TCGplayer product page |

## Configuration

Settings are at the top of `tcg_set_prices.py`:

- `GENERATIONS` – which generations to download, e.g. `[1, 2]`
- `INCLUDE_ALL_SETS` – `True` (default) also downloads every TCGplayer Pokémon set not listed in `SETS`, placing each in a generation by its release date; `False` downloads only the listed sets
- `EXCLUDE_SETS` – TCGplayer set names to leave out when `INCLUDE_ALL_SETS` is on
- `GENERATION_STARTS` – the first release date of each generation, used to place unlisted sets
- `MIXED_GENERATION_SETS` – sets whose cards span many generations (default: Jumbo Cards); these get generation 0 instead of a date-based guess
- `SETS` – the sets in each generation, in release order. Names are matched loosely (case, accents, punctuation, "&" vs "and", and a series prefix or set code like "EX", "XY - " or "SWSH09: " don't matter); unmatched names are reported with the closest TCGplayer names
- `OUTPUT_PREFIX` – start of the output file name (set automatically from `GENERATIONS`)
- `MAX_WORKERS` – how many sets are fetched at once
- `REFRESH_CATALOG` – set to `True` to re-download all card lists instead of using the local cache
- `RECENT_SET_YEARS`, `RECENT_SET_REFRESH_DAYS` – how recent and promo sets' card lists are kept up to date

## Notes

- **Caching:** the bearer token is cached in `.tcg_token.json`, and each set's card list in `.tcg_cache/`, so later runs mostly download prices. Older sets' card lists are kept for good; sets from the last two years and promo sets are re-downloaded weekly or when TCGplayer marks them as changed. Delete either one to start fresh.
- **Generation 10:** the Mega Evolution series is treated as Gen 10 for now. Strictly it belongs to the Gen 9 era (it ties in with *Pokémon Legends: Z-A*); the real Gen 10 games, *Pokémon Winds and Waves*, have no TCG sets yet.
- **Rate limits:** requests that are rate-limited (HTTP 429) or hit a server error are retried automatically with increasing waits.
- **1st Edition Base Set:** TCGplayer lists these under "Base Set (Shadowless)", not "Base Set". The script includes both.
- **Ad hoc queries:** `tcgplayer.http` contains sample API requests for the VS Code [REST Client](https://marketplace.visualstudio.com/items?itemName=humao.rest-client) extension. It reads keys from the same `.env` file.
- TCGplayer is no longer issuing new API keys, so existing keys must be supplied.
