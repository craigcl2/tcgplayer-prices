"""
Download TCGplayer market prices for every card in the Pokémon sets of the
generations you choose (default: Generations 1–10 – every main set from
Base Set through the Mega Evolution series, plus promos and special sets) and save them all to one CSV, sorted by generation, set,
edition and card number.

Uses only the Python standard library – no pip installs needed.

Setup: put your keys in a file named .env in the same folder as this script:
    publicKey = your-public-key
    privateKey = your-private-key
(Environment variables TCG_PUBLIC_KEY and TCG_PRIVATE_KEY take priority if set.)

Optional: to also load each run into PostgreSQL (see schema.sql and db_load.py),
add your database connection string to .env:
    databaseUrl = postgresql://user:password@host:5432/postgres
and install the driver:  python -m pip install "psycopg[binary]"

Optional: to price your own collection from your checklist workbook (see collection.py):
    workbookPath = C:\\Users\\you\\Documents\\PokemonTCG_v11.2.xlsm
"""

import csv
import difflib
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

# ---- Settings -------------------------------------------------------------

# Which generations to download. E.g. [1, 2] for WotC only, [3, 4] for EX through HGSS.
GENERATIONS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]

# Sets in each generation, in release order (the CSV follows this order).
# Names are matched loosely: case, punctuation, "&" vs "and", and a series prefix
# or set code like "EX", "XY - " or "SWSH09: " (e.g. "SWSH09: Brilliant Stars" vs
# "Brilliant Stars") don't matter. If a name doesn't match, the script prints the closest TCGplayer names.
# On TCGplayer, Base Set 1st Edition cards are listed under "Base Set (Shadowless)".
SETS = {
    1: [  # Kanto – Wizards of the Coast, 1999–2000
        "Base Set",
        "Base Set (Shadowless)",
        "Jungle",
        "Fossil",
        "Base Set 2",
        "Team Rocket",
        "Gym Heroes",
        "Gym Challenge",
    ],
    2: [  # Johto – Wizards of the Coast, 2000–2003
        "Neo Genesis",
        "Neo Discovery",
        "Southern Islands",
        "Neo Revelation",
        "Neo Destiny",
        "Legendary Collection",
        "Expedition",
        "Aquapolis",
        "Skyridge",
        "WoTC Promo",
    ],
    3: [  # Hoenn – EX series, 2003–2007
        "Ruby and Sapphire",
        "Sandstorm",
        "Dragon",
        "Team Magma vs Team Aqua",
        "Hidden Legends",
        "FireRed & LeafGreen",
        "Team Rocket Returns",
        "Deoxys",
        "Emerald",
        "Unseen Forces",
        "Delta Species",
        "Legend Maker",
        "Holon Phantoms",
        "Crystal Guardians",
        "Dragon Frontiers",
        "Power Keepers",
        "Nintendo Promos",
        "POP Series 1",
        "POP Series 2",
        "POP Series 3",
        "POP Series 4",
        "POP Series 5",
    ],
    4: [  # Sinnoh – Diamond & Pearl, Platinum and HeartGold SoulSilver, 2007–2011
        "Diamond and Pearl",
        "Mysterious Treasures",
        "Secret Wonders",
        "Great Encounters",
        "Majestic Dawn",
        "Legends Awakened",
        "Stormfront",
        "Platinum",
        "Rising Rivals",
        "Supreme Victors",
        "Arceus",
        "HeartGold SoulSilver",
        "Unleashed",
        "Undaunted",
        "Triumphant",
        "Call of Legends",
        "Diamond and Pearl Promos",
        "HGSS Promos",
        "POP Series 6",
        "POP Series 7",
        "POP Series 8",
        "POP Series 9",
    ],
    5: [  # Unova – Black & White series, 2011–2013
        "Black and White",
        "Emerging Powers",
        "Noble Victories",
        "Next Destinies",
        "Dark Explorers",
        "Dragons Exalted",
        "Dragon Vault",
        "Boundaries Crossed",
        "Plasma Storm",
        "Plasma Freeze",
        "Plasma Blast",
        "Legendary Treasures",
        "Legendary Treasures: Radiant Collection",
        "Black and White Promos",
    ],
    6: [  # Kalos – XY series, 2013–2016
        "Kalos Starter Set",
        "XY Base Set",
        "Flashfire",
        "Furious Fists",
        "Phantom Forces",
        "Primal Clash",
        "Double Crisis",
        "Roaring Skies",
        "Ancient Origins",
        "BREAKthrough",
        "BREAKpoint",
        "Generations",
        "Generations: Radiant Collection",
        "Fates Collide",
        "Steam Siege",
        "Evolutions",
        "XY Promos",
    ],
    7: [  # Alola – Sun & Moon series, 2017–2019
        "SM Base Set",
        "Guardians Rising",
        "Burning Shadows",
        "Shining Legends",
        "Crimson Invasion",
        "Ultra Prism",
        "Forbidden Light",
        "Celestial Storm",
        "Dragon Majesty",
        "Lost Thunder",
        "Team Up",
        "Detective Pikachu",
        "Unbroken Bonds",
        "Unified Minds",
        "Hidden Fates",
        "Hidden Fates: Shiny Vault",
        "Cosmic Eclipse",
        "SM Promos",
    ],
    8: [  # Galar – Sword & Shield series, 2020–2023
        "Sword & Shield Base Set",
        "Rebel Clash",
        "Darkness Ablaze",
        "Champion's Path",
        "Vivid Voltage",
        "Shining Fates",
        "Shining Fates: Shiny Vault",
        "Battle Styles",
        "Chilling Reign",
        "Evolving Skies",
        "Celebrations",
        "Celebrations: Classic Collection",
        "Fusion Strike",
        "Brilliant Stars",
        "Brilliant Stars Trainer Gallery",
        "Astral Radiance",
        "Astral Radiance Trainer Gallery",
        "Pokémon GO",
        "Lost Origin",
        "Lost Origin Trainer Gallery",
        "Silver Tempest",
        "Silver Tempest Trainer Gallery",
        "Crown Zenith",
        "Crown Zenith: Galarian Gallery",
        "Sword & Shield Promo Cards",
    ],
    9: [  # Paldea – Scarlet & Violet series, 2023–2025
        "Scarlet & Violet Base Set",
        "Paldea Evolved",
        "Obsidian Flames",
        "Scarlet & Violet 151",
        "Paradox Rift",
        "Paldean Fates",
        "Temporal Forces",
        "Twilight Masquerade",
        "Shrouded Fable",
        "Stellar Crown",
        "Surging Sparks",
        "Prismatic Evolutions",
        "Journey Together",
        "Destined Rivals",
        "Black Bolt",
        "White Flare",
        "Scarlet & Violet Promo Cards",
    ],
    # Treated as "Gen 10" for now. Strictly, the Mega Evolution series ties in with
    # Pokémon Legends: Z-A (a Gen 9 game); the real Gen 10 (Winds and Waves) has no TCG sets yet.
    10: [  # Mega Evolution series, 2025–
        "Mega Evolution",
        "Phantasmal Flames",
        "Ascended Heroes",
        "Perfect Order",
        "Chaos Rising",
        "Pitch Black",
        "30th Celebration",
        "Delta Reign",  # releases Nov 6, 2026 – skipped with a warning until TCGplayer lists it
        "Mega Evolution Promo",
    ],
}

# Also download every other English Pokémon set TCGplayer lists – promos, deck and blister
# exclusives, World Championship decks, McDonald's, trainer kits, Rumble, prize packs and so
# on. Their generation is assigned from their TCGplayer release date (see GENERATION_STARTS);
# sets with no usable date get generation 0. Set to False for only the sets listed above.
INCLUDE_ALL_SETS = True
# TCGplayer set names to leave out when INCLUDE_ALL_SETS is on (matched like SETS names)
EXCLUDE_SETS = []
# Sets whose cards span many generations – these get generation 0 ("mixed") instead of a
# generation guessed from one release date
MIXED_GENERATION_SETS = [
    "Jumbo Cards", "World Championship Decks", "Deck Exclusives", "League & Championship Cards",
    "Prize Pack Series Cards", "Alternate Art Promos", "Blister Exclusives", "Burger King Promos",
    "Miscellaneous Cards & Products", "Professor Program Promos",
]
# Unlisted sets whose TCGplayer release date is missing (TCGplayer shows today's date for them)
GENERATION_OVERRIDES = {
    "EX Trainer Kit 1: Latias & Latios": 3, "EX Trainer Kit 2: Plusle & Minun": 3,
    "Pikachu World Collection Promos": 4, "First Partner Pack": 8,
}
# First release date of each generation, used to place sets that aren't listed in SETS
GENERATION_STARTS = {
    1: "1999-01-09", 2: "2000-12-16", 3: "2003-06-18", 4: "2007-05-23", 5: "2011-04-25",
    6: "2013-11-08", 7: "2017-02-03", 8: "2020-02-07", 9: "2023-03-31", 10: "2025-09-26",
}

# CSV will be named e.g. gen1-10_prices_2026-10-26.csv
OUTPUT_PREFIX = (f"gen{GENERATIONS[0]}-{GENERATIONS[-1]}" if len(GENERATIONS) > 1
                 else f"gen{GENERATIONS[0]}")
REQUEST_DELAY = 0.2            # seconds to pause between API calls (per worker)
MAX_WORKERS = 4                # sets fetched in parallel
REFRESH_CATALOG = False        # True = re-download card lists instead of using the local cache
POKEMON_CATEGORY_ID = 3        # TCGplayer category ID for Pokémon (English)
INCLUDE_SEALED_PRODUCTS = True    # also keep prices for sealed products (booster boxes, packs, decks ...)
INCLUDE_CONDITION_PRICES = True   # also download per-condition prices (Near Mint ... Damaged) per card
SKU_CATALOG_MAX_PER_RUN = 3000    # new cards whose SKU list is fetched per daily run
                                  # (python tcg_set_prices.py --sku-catalog does all missing cards at once)

API = "https://api.tcgplayer.com"
VERSION = "v1.39.0"
# Project root = the folder above src/ (holds .env, data/, caches); in a notebook cell (no __file__), use the current folder
try:
    BASE_DIR = Path(__file__).resolve().parent.parent
except NameError:
    BASE_DIR = Path.cwd()
# Generated files go under data/ (created automatically; the folder is git-ignored)
PRICES_DIR = BASE_DIR / "data" / "prices"      # daily prices CSVs
REPORTS_DIR = BASE_DIR / "data" / "reports"    # Collection Prices.xlsx and collection_matches.csv
CONFIG_FILE = BASE_DIR / ".env"
TOKEN_CACHE = BASE_DIR / ".tcg_token.json"
# Card lists are saved here after the first run so later runs mostly download prices.
# Older sets are kept for good; recent and promo sets are refreshed (see below).
# Delete the folder to start fresh.
CACHE_DIR = BASE_DIR / ".tcg_cache"
GROUPS_MAX_AGE_DAYS = 7         # how often to re-download the list of sets
RECENT_SET_YEARS = 2            # card lists for sets newer than this (and promo sets)…
RECENT_SET_REFRESH_DAYS = 7     # …are re-downloaded this often, since cards still get added
MAX_RETRIES = 4                 # retries for rate limits (429) and server errors
PAGE_SIZE = 100                # API maximum per request


def load_config(path):
    """Read simple 'key = value' lines; blank lines and # comments are ignored."""
    config = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            config[key.strip()] = value.strip().strip('"').strip("'")
    return config


CONFIG = load_config(CONFIG_FILE)
PUBLIC_KEY = os.environ.get("TCG_PUBLIC_KEY") or CONFIG.get("publicKey", "")
PRIVATE_KEY = os.environ.get("TCG_PRIVATE_KEY") or CONFIG.get("privateKey", "")
DATABASE_URL = os.environ.get("TCG_DATABASE_URL") or CONFIG.get("databaseUrl", "")
# Optional Healthchecks.io ping URL; the service emails you if a run fails or never checks in
HEALTHCHECK_URL = os.environ.get("TCG_HEALTHCHECK_URL") or CONFIG.get("healthcheckUrl", "")
CHECKLIST_DIR = BASE_DIR / "data" / "checklist"


def newest_workbook(configured, prefix, default_dir=CHECKLIST_DIR):
    """The highest-versioned <prefix><version>.xlsm, so a new checklist version needs no .env edit.

    Looks in the folder of the configured path, or default_dir if none is set. Returns the
    configured path unchanged when that folder has no versioned workbook.
    """
    folder = Path(configured).parent if configured else Path(default_dir)
    pattern = re.compile(re.escape(prefix) + r"(\d+(?:\.\d+)*)\.xlsm", re.IGNORECASE)
    found = []
    if folder.is_dir():
        for path in folder.iterdir():
            match = pattern.fullmatch(path.name)
            if match and path.is_file():
                found.append((tuple(int(n) for n in match.group(1).split(".")), str(path)))
    return max(found)[1] if found else configured


# The environment variables name an exact file and skip the newest-version search
WORKBOOK_PATH = (os.environ.get("TCG_WORKBOOK_PATH")
                 or newest_workbook(CONFIG.get("workbookPath", ""), "PokemonTCG_v"))
DUPES_WORKBOOK_PATH = (os.environ.get("TCG_DUPES_WORKBOOK_PATH")
                       or newest_workbook(CONFIG.get("dupesWorkbookPath", ""), "PokemonTCG_Dupes_v"))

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

    if not PUBLIC_KEY or not PRIVATE_KEY or "YOUR_" in PUBLIC_KEY + PRIVATE_KEY:
        sys.exit(f"Add your publicKey and privateKey to {CONFIG_FILE} first.")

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
    for attempt in range(MAX_RETRIES + 1):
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
            # Rate limited or server hiccup – wait and try again (2, 4, 8, 16 s)
            if (e.code == 429 or e.code >= 500) and attempt < MAX_RETRIES:
                time.sleep(2 ** (attempt + 1))
                continue
            sys.exit(f"Request failed ({e.code}) for {url}:\n{text}")
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < MAX_RETRIES:
                time.sleep(2 ** (attempt + 1))
                continue
            sys.exit(f"Request failed for {url}: {e}")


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


# ---- Set lookup -----------------------------------------------------------


def name_key(name):
    """Loose match key: 'EX Ruby & Sapphire' and 'Ruby and Sapphire' -> 'rubysapphire'."""
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()  # é -> e
    words = re.findall(r"[a-z0-9]+", name.lower().replace("&", " and "))
    words = [w for w in words if w != "and"]
    if len(words) > 1 and words[0] == "ex":
        words = words[1:]
    return "".join(words)


def set_family(set_name):
    """'Base Set (Shadowless)' sorts with 'Base Set'; other sets stand alone."""
    return re.sub(r"\(\s*shadowless\s*\)", "", set_name, flags=re.I).strip()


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


# Series prefixes TCGplayer may put in front of a set name without a separator
SERIES_PREFIXES = ["", "bw", "xy", "sm"]
# Set codes TCGplayer puts in front of newer set names, e.g. "XY - ", "SWSH09: ", "SV: "
SET_CODE = re.compile(r"^\s*(?:ex|bw|xy|sm|swsh|sv|me)\s*\d*\s*[:\-–]\s*", re.I)


def build_index(groups):
    """Two lookup tables: full TCGplayer names, and names with the set code removed."""
    full = {name_key(g["name"]): g for g in groups}
    short = {}
    for g in groups:
        stripped = SET_CODE.sub("", g["name"])
        if stripped != g["name"]:
            short.setdefault(name_key(stripped), g)
    return full, short


def lookup(index, name):
    """Find a group by loose name: full names first, then with a series prefix or set code
    removed, also allowing a plural/singular difference."""
    full, short = index
    key = name_key(name)
    variants = [key, key + "s"] + ([key[:-1]] if key.endswith("s") else [])
    for prefix in SERIES_PREFIXES:
        for v in variants:
            if prefix + v in full:
                return full[prefix + v]
    for v in variants:
        if v in short:
            return short[v]
    return None


def find_groups(token, groups=None):
    """Match the configured set names to TCGplayer sets; warn about any that don't match.
    Pass `groups` to work from an already-loaded set list (no API calls)."""
    wanted = [(gen, name) for gen in GENERATIONS for name in SETS.get(gen, [])]
    if not wanted:
        sys.exit("No sets selected. Check GENERATIONS and SETS at the top of the script.")

    if groups is None:
        groups = load_groups(token, force=REFRESH_CATALOG)
        index = build_index(groups)
        if not REFRESH_CATALOG and any(lookup(index, n) is None for _, n in wanted):
            groups = load_groups(token, force=True)  # cached list may be stale – refresh once
    index = build_index(groups)
    return _match_groups(groups, index, wanted)


def _match_groups(groups, index, wanted):

    found, seen, family_rank = [], set(), {}
    for order, (gen, name) in enumerate(wanted):
        g = lookup(index, name)
        if g is None:
            names = {name_key(x["name"]): x["name"] for x in groups}
            names.update({name_key(SET_CODE.sub("", x["name"])): x["name"] for x in groups})
            close = difflib.get_close_matches(name_key(name), list(names), n=5, cutoff=0.6)
            msg = f'WARNING: no set named "{name}" found – skipping.'
            if close:
                msg += " Closest TCGplayer names:\n  " + "\n  ".join(names[c] for c in close)
            print(msg)
            continue
        if g["groupId"] in seen:
            continue
        seen.add(g["groupId"])
        rank = family_rank.setdefault(name_key(set_family(g["name"])), order)
        found.append({"groupId": g["groupId"], "name": g["name"], "generation": gen,
                      "rank": rank, "group": g, "listed": True})

    if INCLUDE_ALL_SETS:
        excluded = {name_key(n) for n in EXCLUDE_SETS}
        excluded |= {name_key(SET_CODE.sub("", n)) for n in EXCLUDE_SETS}
        mixed = {name_key(n) for n in MIXED_GENERATION_SETS}
        overrides = {name_key(n): gen for n, gen in GENERATION_OVERRIDES.items()}
        extra = []
        for g in groups:
            if g["groupId"] in seen:
                continue
            if name_key(g["name"]) in excluded or name_key(SET_CODE.sub("", g["name"])) in excluded:
                continue
            if name_key(g["name"]) in overrides:
                gen = overrides[name_key(g["name"])]
            elif name_key(g["name"]) in mixed or name_key(SET_CODE.sub("", g["name"])) in mixed:
                gen = 0
            else:
                gen = generation_by_date(g.get("publishedOn"))
            if gen not in GENERATIONS and gen != 0:
                continue
            extra.append({"groupId": g["groupId"], "name": g["name"], "generation": gen,
                          "rank": 0, "group": g, "listed": False})
        # Unlisted sets sort after the listed ones in their generation, by release date
        extra.sort(key=lambda x: (x["group"].get("publishedOn") or "9999", x["name"]))
        for i, x in enumerate(extra):
            x["rank"] = len(wanted) + i
        found.extend(extra)
        if extra:
            print(f"Also including {len(extra)} other TCGplayer sets (generation assigned by "
                  f"release date; {sum(x['generation'] == 0 for x in extra)} mixed or undated "
                  f"sets are generation 0)")

    if not found:
        sys.exit("None of the set names matched. Check SETS at the top of the script.")
    return found


def generation_by_date(published_on):
    """Generation whose start date is the latest one on or before the set's release date."""
    day = str(published_on or "")[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or day < GENERATION_STARTS[1]:
        return 0
    # TCGplayer fills a missing release date with the current date – treat those as unknown
    recent = [str(date.fromordinal(date.today().toordinal() - d)) for d in range(4)]
    if day in recent:
        return 0
    return max(gen for gen, start in GENERATION_STARTS.items() if start <= day)


# ---- Download -------------------------------------------------------------


def parse_time(value):
    """TCGplayer timestamps like '2023-09-14T15:30:29.917' -> Unix time (UTC), or None."""
    try:
        return datetime.fromisoformat(str(value)[:19]).replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def cache_is_fresh(cache, group):
    """Old sets: a cached card list is kept for good. Recent and promo sets: re-downloaded
    when TCGplayer marks the set as modified, or every RECENT_SET_REFRESH_DAYS days."""
    if REFRESH_CATALOG or not cache.exists():
        return False
    cached_at = cache.stat().st_mtime
    modified = parse_time(group.get("modifiedOn"))
    if modified and modified > cached_at:
        return False
    published = parse_time(group.get("publishedOn"))
    recent = published is None or time.time() - published < RECENT_SET_YEARS * 365 * 86400
    if recent or "promo" in group["name"].lower():
        return time.time() - cached_at < RECENT_SET_REFRESH_DAYS * 86400
    return True


def get_products(token, group):
    """Return a set's card list, from the local cache when it's still fresh."""
    group_id = group["groupId"]
    cache = CACHE_DIR / f"products_{group_id}.json"
    if cache_is_fresh(cache, group):
        return json.loads(cache.read_text())
    products = api_get_all(token, "catalog/products", {
        "groupId": group_id,
        "productTypes": "Cards",
        "getExtendedFields": "true",
    })
    CACHE_DIR.mkdir(exist_ok=True)
    cache.write_text(json.dumps(products))
    return products


def load_printings(token):
    """TCGplayer's list of Pokémon printings (Normal, Holofoil, …), cached like the set list."""
    cache = CACHE_DIR / "printings.json"
    fresh = cache.exists() and time.time() - cache.stat().st_mtime < GROUPS_MAX_AGE_DAYS * 86400
    if fresh and not REFRESH_CATALOG:
        return json.loads(cache.read_text())
    printings = api_get_all(token, f"catalog/categories/{POKEMON_CATEGORY_ID}/printings")
    CACHE_DIR.mkdir(exist_ok=True)
    cache.write_text(json.dumps(printings))
    return printings


def get_prices(token, group_id):
    data = api_get(token, f"pricing/group/{group_id}")
    return data.get("results") or []


def condition_step(token, groups, fetched, catalog_limit=SKU_CATALOG_MAX_PER_RUN, problems=None):
    """Condition prices for every card that has a price today. Writes <prefix>_conditions_<date>.csv
    and loads the database. Problems here are reported but don't stop the rest of the run."""
    import skus  # condition (SKU) prices
    started = time.time()
    api = lambda path: api_get(token, path)
    info, priced = {}, set()
    for g, (product_list, prices) in zip(groups, fetched):
        priced |= {pr["productId"] for pr in prices}
        for p in product_list:
            info[p["productId"]] = (g["name"], p["name"], extended(p, "Number"))
    info = {pid: v for pid, v in info.items() if pid in priced}

    catalog, got, left = skus.update_catalog(api, CACHE_DIR, list(info), limit=catalog_limit,
                                             workers=MAX_WORKERS)
    sku_ids = [s[0] for pid in info for s in catalog.get(str(pid), [])]
    print(f"Condition prices: {len(sku_ids)} SKUs for {len(info)} cards"
          + (f" ({left} cards still waiting for their SKU list)" if left else ""))
    prices, failed = skus.fetch_prices(api, sku_ids, workers=MAX_WORKERS)
    if failed:
        print(f"  Warning: {failed} SKU price batches failed – today's condition prices are incomplete")
        if problems is not None:
            problems.append("condition prices incomplete")
    rows = skus.build_rows(info, catalog, prices)

    printing_names = {p["printingId"]: p["name"] for p in load_printings(token)}
    conditions = skus.load_conditions(api, CACHE_DIR, POKEMON_CATEGORY_ID)
    condition_names = {c["conditionId"]: c["name"] for c in conditions}
    PRICES_DIR.mkdir(parents=True, exist_ok=True)
    out_path = PRICES_DIR / f"{OUTPUT_PREFIX}_conditions_{date.today()}.csv"
    cols = ["set", "productId", "name", "number", "printing", "condition", "skuId",
            *skus.PRICE_FIELDS]
    with out_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({**r, "printing": printing_names.get(r["printingId"], r["printingId"]),
                        "condition": condition_names.get(r["conditionId"], r["conditionId"])})
    print(f"Wrote {len(rows)} condition prices to {out_path.name} in {time.time() - started:.0f} seconds")

    if DATABASE_URL:
        import db_load
        db_started = time.time()
        n, skipped = db_load.load_skus(DATABASE_URL, date.today(), rows, conditions)
        print(f"Loaded {n} condition prices in {time.time() - db_started:.0f} seconds"
              + (f" ({skipped} skipped: unknown printing, condition or card)" if skipped else ""))
    return rows


def get_sealed_products(token, group):
    """A set's sealed products (booster boxes, packs, decks ...), cached like the card list."""
    group_id = group["groupId"]
    cache = CACHE_DIR / f"sealed_{group_id}.json"
    if cache_is_fresh(cache, group):
        return json.loads(cache.read_text())
    items = api_get_all(token, "catalog/products", {
        "groupId": group_id,
        "productTypes": "Sealed Products",
        "getExtendedFields": "true",
    })
    CACHE_DIR.mkdir(exist_ok=True)
    cache.write_text(json.dumps(items))
    return items


def sealed_step(token, groups, fetched):
    """Sealed products and their prices. The prices are already in `fetched` (TCGplayer sends them
    with the cards'); only the product lists need extra calls, which are cached. Writes
    <prefix>_sealed_<date>.csv and loads the database. Problems here are reported but don't stop
    the rest of the run."""
    started = time.time()
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        sealed = list(pool.map(lambda g: get_sealed_products(token, g["group"]), groups))

    rows = []
    for g, items, (_cards, prices) in zip(groups, sealed, fetched):
        by_id = {p["productId"]: p for p in items}
        for pr in prices:
            p = by_id.get(pr["productId"])
            if not p:
                continue
            rows.append({
                "_rank": g["rank"], "generation": g["generation"], "set": g["name"],
                "productId": p["productId"], "name": p["name"],
                "printing": pr.get("subTypeName") or "",
                "marketPrice": pr.get("marketPrice"), "lowPrice": pr.get("lowPrice"),
                "midPrice": pr.get("midPrice"), "highPrice": pr.get("highPrice"),
                "directLowPrice": pr.get("directLowPrice"), "url": p.get("url", ""),
            })
    rows.sort(key=lambda r: (r["_rank"], r["name"].lower(), r["printing"]))
    for r in rows:
        del r["_rank"]

    PRICES_DIR.mkdir(parents=True, exist_ok=True)
    out_path = PRICES_DIR / f"{OUTPUT_PREFIX}_sealed_{date.today()}.csv"
    cols = ["generation", "set", "productId", "name", "printing", "marketPrice", "lowPrice",
            "midPrice", "highPrice", "directLowPrice", "url"]
    with out_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    products = sum(len(items) for items in sealed)
    priced = sum(1 for r in rows if r["marketPrice"] is not None)
    print(f"Sealed products: {products} products, {len(rows)} price rows ({priced} with a market price) "
          f"to {out_path.name} in {time.time() - started:.0f} seconds")

    if DATABASE_URL:
        import db_load
        db_started = time.time()
        n, price_rows, skipped = db_load.load_sealed(DATABASE_URL, date.today(), groups, sealed, fetched)
        print(f"Loaded {n} sealed products and {price_rows} sealed prices in {time.time() - db_started:.0f} seconds"
              + (f" ({skipped} duplicate price rows ignored)" if skipped else ""))
    return rows


def fetch_set(token, group):
    return get_products(token, group), get_prices(token, group["groupId"])


def extended(product, field):
    for item in product.get("extendedData") or []:
        if item.get("name") == field:
            return item.get("value")
    return ""


# Order editions appear within a set (anything else goes after these)
EDITION_ORDER = ["1st Edition", "Shadowless", "Unlimited", ""]


def edition_of(set_name, printing, generation):
    """1st Edition / Shadowless / Unlimited for WotC sets; blank for later sets (no editions)."""
    if "1st edition" in printing.lower():
        return "1st Edition"
    if "shadowless" in set_name.lower():
        return "Shadowless"
    return "Unlimited" if 1 <= generation <= 2 else ""


def number_key(number):
    """'4/102' -> ('', 4); 'XY01' -> ('XY', 1); 'RC5/RC32' -> ('RC', 5). Plain numbers sort first."""
    m = re.match(r"\s*([A-Za-z]*)\s*0*(\d+)", str(number))
    if not m:
        return ("~", 10**6)  # no number at all – sort last
    return (m.group(1).upper(), int(m.group(2)))


def card_sort_key(row):
    """Sort by set (release order), edition, then collector number."""
    ed = row["edition"]
    ed_rank = EDITION_ORDER.index(ed) if ed in EDITION_ORDER else len(EDITION_ORDER)
    gen = row["generation"] or 99  # generation 0 (unknown) sorts last
    return (gen, row["_rank"], ed_rank, number_key(row["number"]), row["name"], row["printing"])


# ---- Main -----------------------------------------------------------------


def main():
    """Run the daily download. Returns the steps that failed without stopping the run."""
    problems = []
    started = time.time()
    token = get_token()
    groups = find_groups(token)

    if "--sku-catalog" in sys.argv:
        # One-time (resumable) job: fetch the SKU list for every card that doesn't have one yet
        import skus
        ids = [p["productId"] for g in groups for p in get_products(token, g["group"])]
        _, got, left = skus.update_catalog(lambda path: api_get(token, path), CACHE_DIR, ids,
                                           workers=MAX_WORKERS)
        print(f"SKU catalog: fetched {got} cards, {left} still missing")
        return problems
    print(f"Downloading {len(groups)} sets...")

    # Fetch several sets at once; results come back in the same order as `groups`
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        fetched = list(pool.map(lambda g: fetch_set(token, g["group"]), groups))

    rows = []
    for g, (product_list, prices) in zip(groups, fetched):
        products = {p["productId"]: p for p in product_list}
        print(f"  Gen {g['generation']} – {g['name']}: {len(products)} cards")

        for pr in prices:
            p = products.get(pr["productId"])
            if not p:
                continue  # sealed product or other non-card item
            printing = pr.get("subTypeName") or ""
            rows.append({
                "_rank": g["rank"],
                "generation": g["generation"],
                "set": g["name"],
                "edition": edition_of(g["name"], printing, g["generation"]),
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
    for r in rows:
        del r["_rank"]

    PRICES_DIR.mkdir(parents=True, exist_ok=True)
    out_path = PRICES_DIR / f"{OUTPUT_PREFIX}_prices_{date.today()}.csv"
    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["generation"])
        writer.writeheader()
        writer.writerows(rows)

    priced = sum(1 for r in rows if r["marketPrice"] is not None)
    print(f"Wrote {len(rows)} rows ({priced} with a market price) to {out_path.name} "
          f"in {time.time() - started:.0f} seconds")

    if DATABASE_URL:
        import db_load  # only needed when a database is configured
        print("Loading into the database...")
        db_started = time.time()
        try:
            sets_n, cards_n, prices_n = db_load.load(
                DATABASE_URL, date.today(), groups, fetched, load_printings(token))
        except Exception as e:
            sys.exit(f"Database load failed (the CSV was still saved): {type(e).__name__}: {e}")
        print(f"Loaded {sets_n} sets, {cards_n} cards and {prices_n} prices "
              f"in {time.time() - db_started:.0f} seconds")

    if INCLUDE_SEALED_PRODUCTS:
        try:
            sealed_step(token, groups, fetched)
        except BaseException as e:  # api_get exits on a failed request; the card prices are already saved
            if isinstance(e, KeyboardInterrupt):
                raise
            print(f"Sealed products failed ({type(e).__name__}: {e}) – the rest of the run continues")
            problems.append("sealed products")

    if INCLUDE_CONDITION_PRICES:
        try:
            condition_step(token, groups, fetched, problems=problems)
        except Exception as e:  # the product-level prices are already saved
            print(f"Condition prices failed ({type(e).__name__}: {e}) – the rest of the run continues")
            problems.append("condition prices")

    if WORKBOOK_PATH:
        import collection  # prices your own cards from the checklist workbook
        products = {g["groupId"]: prods for g, (prods, _) in zip(groups, fetched)}
        price_rows = [pr for _, prices in fetched for pr in prices]
        try:
            collection.run(WORKBOOK_PATH, groups, products, price_rows, date.today(),
                           DATABASE_URL or None, dupes_path=DUPES_WORKBOOK_PATH or None)
        except Exception as e:
            sys.exit(f"Collection step failed (the prices were still saved): {type(e).__name__}: {e}")

    return problems


def ping_healthcheck(ok):
    """Tell Healthchecks.io how the run went. Sends no data, and never stops the run."""
    if not HEALTHCHECK_URL:
        return
    url = HEALTHCHECK_URL.rstrip("/") + ("" if ok else "/fail")
    try:
        with urllib.request.urlopen(url, timeout=10):
            pass
    except Exception as e:  # the URL is private, so only the error type is printed
        print(f"Healthcheck ping failed ({type(e).__name__})")


def run():
    """main() plus the healthcheck ping. The one-time --sku-catalog job doesn't ping."""
    if "--sku-catalog" in sys.argv:
        main()
        return
    try:
        problems = main()
    except BaseException:  # includes sys.exit from a failed request or database load
        ping_healthcheck(False)
        raise
    ping_healthcheck(not problems)


if __name__ == "__main__":
    run()
