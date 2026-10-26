"""
Download TCGplayer market prices for every card in a list of Pokémon sets
(default: every Wizards of the Coast-era set, Base Set through Skyridge,
plus WoTC promos) and save them all to one CSV, grouped by set and edition.

Uses only the Python standard library – no pip installs needed.

Setup: paste your keys below, or set the environment variables
TCG_PUBLIC_KEY and TCG_PRIVATE_KEY (those take priority if present).
"""

import csv
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

# ---- Settings -------------------------------------------------------------

PUBLIC_KEY = os.environ.get("TCG_PUBLIC_KEY", "YOUR_PUBLIC_KEY")
PRIVATE_KEY = os.environ.get("TCG_PRIVATE_KEY", "YOUR_PRIVATE_KEY")

# Exact TCGplayer set names to include, in release order (the CSV follows this order).
# On TCGplayer, Base Set 1st Edition cards are listed under "Base Set (Shadowless)";
# the other sets keep 1st Edition and Unlimited together in one listing.
SET_NAMES = [
    # Generation 1 (Kanto)
    "Base Set",
    "Base Set (Shadowless)",
    "Jungle",
    "Fossil",
    "Base Set 2",
    "Team Rocket",
    "Gym Heroes",
    "Gym Challenge",
    # Generation 2 (Johto)
    "Neo Genesis",
    "Neo Discovery",
    "Southern Islands",
    "Neo Revelation",
    "Neo Destiny",
    "Legendary Collection",
    # e-Card series (Gen 1 and 2 Pokémon)
    "Expedition Base Set",
    "Aquapolis",
    "Skyridge",
    # Promos released across the whole era
    "WoTC Promo",
]
OUTPUT_PREFIX = "gen1_gen2"    # CSV will be named e.g. gen1_gen2_prices_2026-10-18.csv
REQUEST_DELAY = 0.2            # seconds to pause between API calls (per worker)
MAX_WORKERS = 4                # sets fetched in parallel
REFRESH_CATALOG = False        # True = re-download card lists instead of using the local cache
POKEMON_CATEGORY_ID = 3        # TCGplayer category ID for Pokémon

API = "https://api.tcgplayer.com"
VERSION = "v1.39.0"
# Save files next to the script; in a notebook cell (no __file__), use the current folder
try:
    BASE_DIR = Path(__file__).resolve().parent
except NameError:
    BASE_DIR = Path.cwd()
TOKEN_CACHE = BASE_DIR / ".tcg_token.json"
# Card lists for vintage sets never change, so they're saved here after the first run
# and only prices are downloaded on later runs. Delete the folder to start fresh.
CACHE_DIR = BASE_DIR / ".tcg_cache"
GROUPS_MAX_AGE_DAYS = 30
PAGE_SIZE = 100                # API maximum per request

# ---- Auth -----------------------------------------------------------------


def get_token():
    """Return a bearer token, reusing a cached one until it's near expiry."""
    if TOKEN_CACHE.exists():
        try:
            cached = json.loads(TOKEN_CACHE.read_text())
            if cached["expires_at"] > time.time() + 300:
                return cached["access_token"]
        except (ValueError, KeyError):
            pass  # corrupt cache – just fetch a new token

    if "YOUR_" in PUBLIC_KEY or "YOUR_" in PRIVATE_KEY:
        sys.exit("Set PUBLIC_KEY and PRIVATE_KEY at the top of the script first.")

    body = urllib.parse.urlencode({
        "grant_type": "client_credentials",
        "client_id": PUBLIC_KEY,
        "client_secret": PRIVATE_KEY,
    }).encode()
    req = urllib.request.Request(
        f"{API}/token",
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as e:
        sys.exit(f"Token request failed ({e.code}): {e.read().decode(errors='replace')}")

    TOKEN_CACHE.write_text(json.dumps({
        "access_token": data["access_token"],
        "expires_at": time.time() + int(data["expires_in"]),
    }))
    return data["access_token"]


# ---- API helpers ----------------------------------------------------------


def api_get(token, path, params=None):
    """GET an API endpoint and return the parsed JSON body."""
    url = f"{API}/{VERSION}/{path.lstrip('/')}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={
        "Authorization": f"bearer {token}",
        "Accept": "application/json",
        "User-Agent": "tcg-set-prices-script",
    })
    time.sleep(REQUEST_DELAY)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        text = e.read().decode(errors="replace")
        # TCGplayer returns 404 with a JSON body when a query has no results
        if e.code == 404:
            try:
                return json.loads(text)
            except ValueError:
                pass
        sys.exit(f"Request failed ({e.code}) for {url}:\n{text}")


def api_get_all(token, path, params=None):
    """Page through an endpoint that supports offset/limit and return all results."""
    params = dict(params or {})
    results, offset = [], 0
    while True:
        params.update({"offset": offset, "limit": PAGE_SIZE})
        data = api_get(token, path, params)
        page = data.get("results") or []
        results.extend(page)
        offset += len(page)
        total = data.get("totalItems", offset)
        if not page or offset >= total:
            return results


# ---- Main steps -----------------------------------------------------------


def load_groups(token, force=False):
    """Return the list of Pokémon sets, cached locally for GROUPS_MAX_AGE_DAYS."""
    cache = CACHE_DIR / "groups.json"
    fresh = cache.exists() and time.time() - cache.stat().st_mtime < GROUPS_MAX_AGE_DAYS * 86400
    if fresh and not force:
        return json.loads(cache.read_text())
    groups = api_get_all(token, f"catalog/categories/{POKEMON_CATEGORY_ID}/groups")
    CACHE_DIR.mkdir(exist_ok=True)
    cache.write_text(json.dumps(groups))
    return groups


def find_groups(token, set_names):
    """Look up each set name; warn and skip any that don't match exactly."""
    groups = load_groups(token, force=REFRESH_CATALOG)
    by_name = {g["name"].strip().lower(): g for g in groups}
    if any(n.strip().lower() not in by_name for n in set_names) and not REFRESH_CATALOG:
        groups = load_groups(token, force=True)  # cached list may be stale – refresh once
        by_name = {g["name"].strip().lower(): g for g in groups}
    found = []
    for name in set_names:
        g = by_name.get(name.strip().lower())
        if g:
            found.append((g["groupId"], g["name"]))
            continue
        close = sorted(x["name"] for x in groups if name.lower() in x["name"].lower())
        msg = f'WARNING: no set named "{name}" found – skipping.'
        if close:
            msg += " Similar names:\n  " + "\n  ".join(close)
        print(msg)
    if not found:
        sys.exit("None of the set names matched. Check SET_NAMES at the top of the script.")
    return found


def get_products(token, group_id):
    """Return a set's card list, from the local cache when available."""
    cache = CACHE_DIR / f"products_{group_id}.json"
    if cache.exists() and not REFRESH_CATALOG:
        return json.loads(cache.read_text())
    products = api_get_all(token, "catalog/products", {
        "groupId": group_id,
        "productTypes": "Cards",
        "getExtendedFields": "true",
    })
    CACHE_DIR.mkdir(exist_ok=True)
    cache.write_text(json.dumps(products))
    return products


def get_prices(token, group_id):
    data = api_get(token, f"pricing/group/{group_id}")
    return data.get("results") or []


def extended(product, field):
    for item in product.get("extendedData") or []:
        if item.get("name") == field:
            return item.get("value")
    return ""


# Order editions appear in the CSV (anything else goes after these)
EDITION_ORDER = ["1st Edition", "Shadowless", "Unlimited"]


def edition_of(set_name, printing):
    """Classify a row as 1st Edition, Shadowless, or Unlimited."""
    if "1st edition" in printing.lower():
        return "1st Edition"
    if "shadowless" in set_name.lower():
        return "Shadowless"
    return "Unlimited"


def set_family(set_name):
    """'Base Set (Shadowless)' belongs with 'Base Set'; other sets stand alone."""
    return set_name.replace("(Shadowless)", "").strip()


def set_rank(set_name):
    """Position of the set's family in SET_NAMES (release order)."""
    family = set_family(set_name).lower()
    for i, name in enumerate(SET_NAMES):
        if set_family(name).lower() == family:
            return i
    return len(SET_NAMES)


def card_sort_key(row):
    """Group by set, then edition, then collector number ('4/102' -> 4); unnumbered items last."""
    ed = row["edition"]
    ed_rank = EDITION_ORDER.index(ed) if ed in EDITION_ORDER else len(EDITION_ORDER)
    num = str(row["number"]).split("/")[0]
    num_key = int(num) if num.isdigit() else 10**6
    return (set_rank(row["set"]), ed_rank, num_key, row["name"], row["printing"])


def fetch_set(token, group_id):
    return get_products(token, group_id), get_prices(token, group_id)


def main():
    started = time.time()
    token = get_token()
    groups = find_groups(token, SET_NAMES)

    # Fetch several sets at once; results come back in SET_NAMES order
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        fetched = list(pool.map(lambda g: fetch_set(token, g[0]), groups))

    rows = []
    for (group_id, group_name), (product_list, prices) in zip(groups, fetched):
        products = {p["productId"]: p for p in product_list}
        print(f"{group_name} (groupId {group_id}): {len(products)} cards")

        for pr in prices:
            p = products.get(pr["productId"])
            if not p:
                continue  # sealed product or other non-card item
            printing = pr.get("subTypeName") or ""
            rows.append({
                "edition": edition_of(group_name, printing),
                "set": group_name,
                "productId": p["productId"],
                "name": p["name"],
                "number": extended(p, "Number"),
                "rarity": extended(p, "Rarity"),
                "printing": printing,
                "marketPrice": pr.get("marketPrice"),
                "lowPrice": pr.get("lowPrice"),
                "midPrice": pr.get("midPrice"),
                "highPrice": pr.get("highPrice"),
                "directLowPrice": pr.get("directLowPrice"),
                "url": p.get("url", ""),
            })
    rows.sort(key=card_sort_key)

    out_path = BASE_DIR / f"{OUTPUT_PREFIX}_prices_{date.today()}.csv"
    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["edition"])
        writer.writeheader()
        writer.writerows(rows)

    priced = sum(1 for r in rows if r["marketPrice"] is not None)
    print(f"Wrote {len(rows)} rows ({priced} with a market price) to {out_path.name} "
          f"in {time.time() - started:.0f} seconds")


if __name__ == "__main__":
    main()
