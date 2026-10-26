# TCGplayer Vintage Pokémon Prices

Downloads current TCGplayer market prices for every card in the Wizards of the Coast–era Pokémon sets (Base Set through Skyridge, plus WoTC promos) and saves them to a single CSV, grouped by set, then edition (1st Edition → Shadowless → Unlimited), then card number.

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

Output is written to `gen1_gen2_prices_<date>.csv` in the project folder.

To view the most valuable cards from the latest run (requires pandas):
```python
import pandas as pd, glob, os
df = pd.read_csv(max(glob.glob("*_prices_*.csv"), key=os.path.getmtime))
df.sort_values("marketPrice", ascending=False).head(20)
```

## CSV columns

| Column | Description |
|---|---|
| `edition` | 1st Edition, Shadowless, or Unlimited |
| `set` | TCGplayer set name |
| `productId` | TCGplayer product ID |
| `name`, `number`, `rarity` | Card details |
| `printing` | TCGplayer printing, e.g. "1st Edition Holofoil", "Reverse Holofoil" |
| `marketPrice`, `lowPrice`, `midPrice`, `highPrice`, `directLowPrice` | Prices in USD |
| `url` | TCGplayer product page |

## Configuration

Settings are at the top of `tcg_set_prices.py`:

- `SET_NAMES` – sets to include, in the order they appear in the CSV
- `OUTPUT_PREFIX` – start of the output file name
- `MAX_WORKERS` – how many sets are fetched at once
- `REFRESH_CATALOG` – set to `True` to re-download card lists instead of using the local cache

## Notes

- **Caching:** the bearer token is cached in `.tcg_token.json`, and each set's card list in `.tcg_cache/`. Vintage card lists don't change, so later runs download only prices. Delete either one to start fresh.
- **1st Edition Base Set:** TCGplayer lists these under "Base Set (Shadowless)", not "Base Set". The script includes both.
- **Ad hoc queries:** `tcgplayer.http` contains sample API requests for the VS Code [REST Client](https://marketplace.visualstudio.com/items?itemName=humao.rest-client) extension. It reads keys from the same `.env` file.
- TCGplayer is no longer issuing new API keys, so existing keys must be supplied.
