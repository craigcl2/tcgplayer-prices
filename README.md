# TCGplayer Pokémon Prices – Generations 1–10

Downloads current TCGplayer market prices for every card in Pokémon TCG Generations 1–10 – every main set from Base Set (1999) through the Mega Evolution series, plus Black Star promos and special sets such as POP Series, Radiant Collections, Shiny Vaults and Trainer Galleries – and saves them to a single CSV, sorted by generation, set (in release order), edition (1st Edition → Shadowless → Unlimited, for Wizards of the Coast sets), then card number.

## Setup

1. Install Python 3 (no extra packages needed for the download script).
2. Copy `.env.example` to `.env` and add your TCGplayer API keys:
   ```
   publicKey = your-public-key
   privateKey = your-private-key
   ```
   `.env` is listed in `.gitignore`, so your keys are never committed.

## Usage

**From VS Code:** open `tcg_set_prices.py` and click **▶ Run**.

**From a notebook:** in a cell in the same folder, run:
```python
%run tcg_set_prices.py
```

Output is written to `gen1-10_prices_<date>.csv` in the project folder.

To view the most valuable cards from the latest run (requires pandas):
```python
import pandas as pd, glob, os
df = pd.read_csv(max(glob.glob("*_prices_*.csv"), key=os.path.getmtime))
df.sort_values("marketPrice", ascending=False).head(20)
```

## CSV columns

| Column | Description |
|---|---|
| `generation` | 1–10 (10 = Mega Evolution series) |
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
