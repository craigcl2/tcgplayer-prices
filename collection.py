"""
Match the cards in your Pokémon TCG checklist workbook (MasterEmerald's checklist,
e.g. PokemonTCG_v11.2.xlsm) to TCGplayer products, then:

  * write "Collection Prices.xlsx" – a companion workbook with prices next to every
    card, one sheet per checklist tab, plus a summary, an all-cards list and a
    "Needs Review" list of cards that couldn't be matched confidently
  * write collection_matches.csv – the full match table, one row per card × variant
  * optionally load your collection into the database ("collection" schema, see
    collection_schema.sql)

Your checklist workbook is only ever read, never changed.

Runs automatically at the end of tcg_set_prices.py when workbookPath is set in .env:
    workbookPath = C:\\Users\\you\\Documents\\PokemonTCG_v11.2.xlsm

Or on its own, using the TCGplayer card lists cached by the last download and the newest
prices CSV (handy after editing match_overrides.csv):
    python collection.py

Two files control matching – both are plain CSVs you can edit in Excel:
  set_mapping.csv      which TCGplayer set(s) each checklist tab corresponds to
  match_overrides.csv  per-card corrections: force a TCGplayer product, or "none"
"""

import csv
import difflib
import glob
import json
import os
import re
import sys
import time
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import tcg_set_prices as tsp

BASE_DIR = tsp.BASE_DIR
MAPPING_FILE = BASE_DIR / "set_mapping.csv"
OVERRIDES_FILE = BASE_DIR / "match_overrides.csv"
REPORT_FILE = tsp.REPORTS_DIR / "Collection Prices.xlsx"
MATCHES_FILE = tsp.REPORTS_DIR / "collection_matches.csv"
DUPES_MATCHES_FILE = tsp.REPORTS_DIR / "duplicates_matches.csv"
DUPES_ORPHANS_FILE = tsp.REPORTS_DIR / "duplicates_without_unique.csv"

# Sheets in the checklist that use the card-list layout but aren't sets
SKIP_SHEETS = {"Card Search"}
# Confidence levels counted in the headline collection value
CONFIDENT = {"manual", "high", "medium"}
PRICE_FIELDS = ("marketPrice", "lowPrice", "midPrice", "highPrice", "directLowPrice")
OVERRIDE_COLUMNS = ["checklist_tab", "name", "number", "variant",
                    "tcgplayer_product_id", "tcgplayer_printing", "note"]


# ---- Text helpers -----------------------------------------------------------


def _ascii(text):
    text = str(text).replace("♀", " F").replace("♂", " M").replace("’", "'")
    text = text.replace("☆", " Star").replace("★", " Star").replace("δ", " Delta Species")
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()


def _words(text):
    return re.findall(r"[a-z0-9]+", _ascii(text).lower().replace("&", " and "))


def compact(text):
    """'Tapu Lele-GX' and 'Tapu Lele GX' -> 'tapulelegx'."""
    return "".join(w for w in _words(text) if w != "and")


def base_name(product_name):
    """TCGplayer name without '(Full Art)'-style tags or a trailing ' - 4/102' number."""
    name = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", str(product_name))
    name = re.sub(r"\s+-\s+\S*\d\S*\s*$", " ", name)
    return name.strip()


def tag_words(product_name):
    """Words from a TCGplayer name's tags: 'Charizard (Secret) - 4/102 (Jumbo)' -> {secret, jumbo}."""
    tags = re.findall(r"\(([^)]*)\)|\[([^\]]*)\]", str(product_name))
    words = set()
    for a, b in tags:
        words.update(_words(a or b))
    return {w for w in words if not w.isdigit()}


def norm_number(value):
    """'004/102' -> ('', 4, ''); 'TG05/TG30' -> ('TG', 5, ''); 'SWSH001' -> ('SWSH', 1, '')."""
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip().upper()
    if not text:
        return None
    text = text.split("/")[0].replace(" ", "").replace("-", "")
    m = re.fullmatch(r"([A-Z]*?)0*(\d+)([A-Z]*)", text)
    return (m.group(1), int(m.group(2)), m.group(3)) if m else ("?", text, "")


STOPWORDS = set("""a an and the of in on for to with from by at or is it its this that
    set sets card cards promo promos pokemon tcg holo holofoil non edition unlimited
    collection box pack packs deck decks series black star exclusive exclusives
    """.split())


# ---- Checklist workbook --------------------------------------------------------


@dataclass
class Card:
    key: str
    tab: str
    row: int
    name: str
    set_name: str
    number: object
    card_type: object
    hp: object
    stage: object
    label: str           # header of column G: 'Rarity', 'Description', …
    detail: str          # value of column G
    variants: list       # [(variant, quantity or None if '-' / not available)]
    context: set = field(default_factory=set)


def _quantity(value):
    """Ownership cell -> int, or None when the variant doesn't exist ('-') / cell is a note."""
    if value is None:
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if text == "":
        return 0
    if text in ("-", "–"):
        return None
    if text.lower() in ("x", "✓", "✔", "y", "yes"):
        return 1
    if text.isdigit():
        return int(text)
    return 0  # a note typed into the cell


def read_checklist(path):
    """Read every card-list tab of the checklist workbook (read-only)."""
    import openpyxl  # comes with Anaconda; otherwise: python -m pip install openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    cards, tab_order, variants_by_tab = [], [], {}
    try:
        version = None
        if "Start" in wb.sheetnames:
            for row in wb["Start"].iter_rows(max_row=10, values_only=True):
                for v in row:
                    m = re.search(r"v(\d+(?:\.\d+)*)", str(v or ""))
                    if m and "Checklist" in str(row):
                        version = m.group(1)
        for sheet in wb.sheetnames:
            if sheet in SKIP_SHEETS:
                continue
            ws = wb[sheet]
            header = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
            if tuple(header[:3]) != ("Name", "Set Name", "Number"):
                continue
            header = list(header)
            end = header.index("Home") if "Home" in header else len(header)
            var_cols = [(i, str(header[i]).strip()) for i in range(7, end)
                        if header[i] not in (None, "")]
            label = str(header[6] or "")
            tab_order.append(sheet)
            variants_by_tab[sheet] = [v for _, v in var_cols]
            seen = Counter()
            for r, row in enumerate(ws.iter_rows(min_row=2, max_col=max(end, 8), values_only=True), 2):
                if not row or row[0] in (None, ""):
                    continue
                name = str(row[0]).strip()
                vals = [(v, _quantity(row[i]) if i < len(row) else 0) for i, v in var_cols]
                has_data = any(row[c] not in (None, "") for c in (1, 2)) or any(
                    row[i] not in (None, "") for i, _ in var_cols if i < len(row))
                if not has_data:
                    continue
                set_name = "" if row[1] is None else str(row[1]).strip()
                number = row[2]
                detail = "" if row[6] is None else str(row[6]).strip()
                ident = f"{sheet}|{name}|{'' if number is None else number}|{detail}"
                seen[ident] += 1
                key = ident if seen[ident] == 1 else f"{ident}#{seen[ident]}"
                cards.append(Card(key, sheet, r, name, set_name, number, row[3], row[4],
                                  row[5], label, detail, vals))
    finally:
        wb.close()
    return cards, tab_order, variants_by_tab, version


# ---- TCGplayer data ------------------------------------------------------------


class TcgData:
    """TCGplayer sets, products and today's prices, indexed for matching."""

    def __init__(self, found_groups, products_by_group, price_rows):
        self.groups = {g["groupId"]: g for g in found_groups}
        self.index = tsp.build_index([g["group"] for g in found_groups])
        self.products = {}                       # productId -> product dict (+ _group)
        self.by_group = defaultdict(list)
        self.prices = {}                         # (productId, printing) -> {field: value}
        self.printings = defaultdict(list)       # productId -> [printing names]
        for gid, products in products_by_group.items():
            for p in products:
                p = dict(p)
                p["_group"] = gid
                p["_base"] = compact(base_name(p["name"]))
                p["_tags"] = tag_words(p["name"])
                p["_num"] = norm_number(tsp.extended(p, "Number") or None)
                p["_ctx"] = set(_words(p["name"])) | set(_words(self.groups[gid]["name"]))
                self.products[p["productId"]] = p
                self.by_group[gid].append(p)
        for pr in price_rows:
            pid, printing = pr["productId"], pr.get("subTypeName") or ""
            if pid not in self.products:
                continue
            if (pid, printing) not in self.prices:
                self.printings[pid].append(printing)
            self.prices[(pid, printing)] = {f: pr.get(f) for f in PRICE_FIELDS}
        # number and name-word indexes per group
        self.num_index = defaultdict(list)
        self.word_index = defaultdict(list)
        for gid, products in self.by_group.items():
            for p in products:
                if p["_num"]:
                    self.num_index[(gid, p["_num"][1])].append(p)
                for w in set(_words(base_name(p["name"]))) - STOPWORDS:
                    self.word_index[(gid, w)].append(p)

    def group_by_name(self, name):
        for g in self.groups.values():
            if g["name"] == name:
                return g
        g = tsp.lookup(self.index, name)
        return self.groups.get(g["groupId"]) if g else None


# ---- Set mapping and overrides -------------------------------------------------


def load_mapping(tcg, tab_order):
    """set_mapping.csv -> {tab: (group ids, fallback_allowed)}; warns about unknown names."""
    mapping = {}
    if MAPPING_FILE.exists():
        with MAPPING_FILE.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                tab = (row.get("checklist_tab") or "").strip()
                if not tab:
                    continue
                gids = []
                for name in (row.get("tcgplayer_sets") or "").split(";"):
                    name = name.strip()
                    if not name:
                        continue
                    g = tcg.group_by_name(name)
                    if g:
                        gids.append(g["groupId"])
                    else:
                        print(f'  Note: set_mapping.csv – TCGplayer set "{name}" (tab "{tab}") '
                              f"wasn't downloaded; check GENERATIONS / INCLUDE_ALL_SETS")
                fallback = (row.get("fallback_to_card_set") or "yes").strip().lower() != "no"
                mapping[tab] = (gids, fallback)
    else:
        print(f"  Note: {MAPPING_FILE.name} not found – matching tabs to TCGplayer sets by name")
    for tab in tab_order:
        if tab not in mapping:
            g = tcg.group_by_name(tab)
            mapping[tab] = ([g["groupId"]] if g else [], True)
            if not g:
                print(f'  Note: checklist tab "{tab}" has no TCGplayer set – add it to {MAPPING_FILE.name}')
    return mapping


def load_overrides():
    if not OVERRIDES_FILE.exists():
        with OVERRIDES_FILE.open("w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerow(OVERRIDE_COLUMNS)
        return {}
    overrides = {}
    with OVERRIDES_FILE.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            key = ((row.get("checklist_tab") or "").strip(), (row.get("name") or "").strip(),
                   (row.get("number") or "").strip(), (row.get("variant") or "").strip())
            if key[0] and key[1]:
                overrides[key] = ((row.get("tcgplayer_product_id") or "").strip(),
                                  (row.get("tcgplayer_printing") or "").strip())
    return overrides


# ---- Matching --------------------------------------------------------------------


@dataclass
class Match:
    card: Card
    variant: str
    quantity: int
    product: dict = None
    printing: str = None
    confidence: str = "unmatched"     # manual / high / medium / low / approximate / unmatched
    method: str = ""
    score: float = 0.0
    note: str = ""

    @property
    def price(self):
        if self.product is None or self.printing is None:
            return {}
        return self.tcg_prices.get((self.product["productId"], self.printing), {})


PATTERN_WORDS = {"Poké Ball": "pokeball", "Master Ball": "masterball"}


def _card_context(card, mapping_groups, tcg):
    words = set(_words(card.tab)) | set(_words(card.set_name)) | set(_words(card.detail))
    words |= tag_words(card.name)   # '[High Plains]', '(Staff)' in the card's own name
    words |= set(_words(card.stage or "")) | set(_words(card.card_type or ""))
    return {w for w in words if w not in STOPWORDS}


def _score(card, cname, cnum, ctx, p):
    sim = difflib.SequenceMatcher(None, cname, p["_base"]).ratio() if cname and p["_base"] else 0
    if cname and p["_base"] and (cname in p["_base"] or p["_base"] in cname):
        sim = max(sim, 0.9 if min(len(cname), len(p["_base"])) >= 4 else sim)
    if cname == p["_base"]:
        sim = 1.0
    pnum = p["_num"]
    if cnum is None or pnum is None:
        num = 0
    elif cnum == pnum:
        num = 2
    elif cnum[1:] == pnum[1:]:
        num = 1           # same number, different prefix (e.g. 'SVP 001' vs '001')
    elif cnum[1] == pnum[1] and (not cnum[2] or not pnum[2]):
        num = 1           # '50a' vs '50' 
    else:
        num = -1
    score = 50 * sim + {2: 40, 1: 20, 0: 0, -1: -40}[num]
    tags = p["_tags"] - {"holo", "holofoil"}
    if tags:
        overlap = len(tags & ctx) / len(tags)
        score += 20 * overlap - 12 * (1 - overlap)
    extra = (p["_ctx"] - set(_words(base_name(p["name"])))) - STOPWORDS
    if extra and ctx:
        score += min(15, 5 * len(extra & ctx))
    return score, sim, num


def _candidates(tcg, gids, cname, cnum, cwords):
    seen, out = set(), []
    for gid in gids:
        pools = []
        if cnum is not None:
            pools.append(tcg.num_index.get((gid, cnum[1]), []))
        # products sharing one of the card's two rarest name words
        lists = sorted((tcg.word_index.get((gid, w), []) for w in cwords), key=len)
        pools.extend(l for l in lists[:2] if l)
        for pool in pools:
            for p in pool:
                if p["productId"] not in seen:
                    seen.add(p["productId"])
                    out.append(p)
    return out


def _pattern_of(product):
    """'Eevee (Poke Ball Pattern)' -> 'pokeball'; plain cards (incl. the Poké Ball trainer) -> None."""
    m = re.search(r"(poke|master)\s*ball\s*(pattern|reverse|holo)", _ascii(product["name"]).lower())
    return (m.group(1) + "ball") if m else None


def _allowed(p, variant, tcg, shadowless_gids):
    pattern = _pattern_of(p)
    wanted = PATTERN_WORDS.get(variant)
    if wanted or pattern:
        return pattern == wanted
    if shadowless_gids:
        in_shadowless = p["_group"] in shadowless_gids
        if variant in ("Shadowless", "1st Edition"):
            return in_shadowless
        return not in_shadowless
    return True


PRINTING_PREFS = {
    "1st Edition": ["1st Edition Holofoil", "1st Edition", "1st Edition Normal"],
    "Shadowless": ["Unlimited Holofoil", "Unlimited", "Holofoil", "Normal"],
    "Unlimited": ["Holofoil", "Normal", "Unlimited Holofoil", "Unlimited"],
    "Rev Holo": ["Reverse Holofoil"],
    "Poké Ball": ["Reverse Holofoil", "Holofoil", "Normal"],
    "Master Ball": ["Reverse Holofoil", "Holofoil", "Normal"],
    "Holo Variant": ["Holofoil", "Reverse Holofoil"],
    "Additional": [],
}


def _pick_printing(card, variant, available):
    """Choose the TCGplayer printing for a checklist variant column. Returns (printing, note)."""
    if not available:
        return None, "no TCGplayer price for this card"
    if len(available) == 1 and variant not in ("1st Edition", "Rev Holo", "Shadowless"):
        return available[0], ""
    text = f"{card.detail} {card.name}".lower()
    if variant in ("Have", "Unlimited") or variant not in PRINTING_PREFS:
        if "reverse" in text and "Reverse Holofoil" in available:
            return "Reverse Holofoil", ""
        if re.search(r"non[- ]?holo", text):
            for p in ("Normal", "Unlimited", "1st Edition"):
                if p in available:
                    return p, ""
        prefs = ["Holofoil", "Normal", "Unlimited Holofoil", "Unlimited",
                 "1st Edition Holofoil", "1st Edition", "Reverse Holofoil"]
        if variant == "Unlimited":
            avail = [a for a in available if "1st edition" not in a.lower() and "reverse" not in a.lower()]
            holo_card = re.search(r"holo|rare|ex|gx|v\b|vmax|vstar|full art|secret|illustration",
                                  f"{card.detail}".lower())
            if "Holofoil" in avail and "Normal" in avail:
                return ("Holofoil" if holo_card else "Normal"), "both normal and holofoil exist – chosen by rarity"
            prefs = ["Holofoil", "Normal", "Unlimited Holofoil", "Unlimited"]
            available = avail or available
        for p in prefs:
            if p in available:
                note = "" if len(available) == 1 else f"several printings ({', '.join(available)})"
                return p, note
        return available[0], f"several printings ({', '.join(available)})"
    for p in PRINTING_PREFS[variant]:
        if p in available:
            return p, ""
    if variant == "1st Edition":
        for a in available:
            if "1st edition" in a.lower():
                return a, ""
    return None, f"TCGplayer has no {variant} printing ({', '.join(available)})"


def match_cards(cards, tcg, mapping, overrides):
    matches = []
    set_name_groups = {}
    for card in cards:
        gids, fallback = mapping.get(card.tab, ([], True))
        shadowless = {g for g in gids if "shadowless" in tcg.groups[g]["name"].lower()}
        cname = compact(base_name(card.name))
        cnum = norm_number(card.number)
        cwords = set(_words(base_name(card.name))) - STOPWORDS
        ctx = _card_context(card, gids, tcg)
        # the card's own set (Set Name column), for cards the mapped sets don't have
        fb_gids = []
        if fallback and card.set_name:
            if card.set_name not in set_name_groups:
                own = mapping.get(card.set_name, ([], True))[0][:1]
                if not own:
                    g = tcg.group_by_name(card.set_name)
                    own = [g["groupId"]] if g else []
                set_name_groups[card.set_name] = own
            fb_gids = [g for g in set_name_groups[card.set_name] if g not in gids]

        pool = _candidates(tcg, gids, cname, cnum, cwords)
        fb_pool = None
        for variant, qty in card.variants:
            if qty is None:
                continue  # variant doesn't exist for this card
            m = Match(card, variant, qty)
            m.tcg_prices = tcg.prices
            okey = (card.tab, card.name, "" if card.number is None else str(card.number), variant)
            okey_any = okey[:3] + ("",)
            ov = overrides.get(okey) or overrides.get(okey_any)
            if ov:
                pid, printing = ov
                if pid.lower() in ("none", "skip", "0"):
                    m.method, m.note = "override", "marked as not on TCGplayer"
                    matches.append(m)
                    continue
                p = tcg.products.get(int(pid)) if pid.isdigit() else None
                if p:
                    m.product, m.confidence, m.method = p, "manual", "override"
                    avail = tcg.printings.get(p["productId"], [])
                    if printing:
                        m.printing = printing if printing in avail else None
                        if m.printing is None:
                            m.note = f'printing "{printing}" has no price ({", ".join(avail)})'
                    else:
                        m.printing, m.note = _pick_printing(card, variant, avail)
                    matches.append(m)
                    continue
                m.note = f"override product {pid} not found in downloaded TCGplayer data"

            best = _best(card, variant, cname, cnum, ctx, pool, tcg, shadowless)
            approximate = False
            if best is None and fb_gids:
                if fb_pool is None:
                    fb_pool = _candidates(tcg, fb_gids, cname, cnum, cwords)
                best = _best(card, variant, cname, cnum, ctx, fb_pool, tcg, set())
                approximate = best is not None
            if best is None:
                m.method = "no candidates" if not gids and not fb_gids else "no match"
                matches.append(m)
                continue
            p, score, sim, num, margin = best
            m.product, m.score = p, round(score, 1)
            if approximate:
                m.confidence, m.method = "approximate", "card's own set"
                m.note = "matched to the regular card from its set – price is only a guide"
            elif num == 2 and sim >= 0.85 and margin >= 8:
                m.confidence, m.method = "high", "number + name"
            elif (num >= 1 and sim >= 0.7) or (num == 0 and sim >= 0.95 and margin >= 8):
                m.confidence, m.method = "medium", "number + name" if num else "name"
            else:
                m.confidence, m.method = "low", "best guess"
            m.printing, note = _pick_printing(card, variant, tcg.printings.get(p["productId"], []))
            m.note = "; ".join(x for x in (m.note, note) if x)
            matches.append(m)
    return matches


def _best(card, variant, cname, cnum, ctx, pool, tcg, shadowless):
    scored = []
    for p in pool:
        if not _allowed(p, variant, tcg, shadowless):
            continue
        score, sim, num = _score(card, cname, cnum, ctx, p)
        scored.append((score, sim, num, p))
    if not scored:
        return None
    scored.sort(key=lambda s: -s[0])
    score, sim, num, p = scored[0]
    if score < 45 or sim < 0.5:
        return None
    margin = score - scored[1][0] if len(scored) > 1 else 99
    return p, score, sim, num, margin


# ---- Prices loading for standalone runs ------------------------------------------


def _latest_price_csv():
    files = [f for f in glob.glob(str(tsp.PRICES_DIR / "*_prices_*.csv"))]
    return max(files, key=os.path.getmtime) if files else None


def load_cached_tcg():
    """Rebuild TCGplayer data from the download cache and the newest prices CSV."""
    cache = tsp.CACHE_DIR / "groups.json"
    if not cache.exists():
        sys.exit("No cached TCGplayer data yet – run tcg_set_prices.py once first.")
    groups = tsp.find_groups(None, groups=json.loads(cache.read_text()))
    products = {}
    for g in groups:
        f = tsp.CACHE_DIR / f"products_{g['groupId']}.json"
        if f.exists():
            products[g["groupId"]] = json.loads(f.read_text())
    price_rows, price_date = [], None
    latest = _latest_price_csv()
    if latest:
        m = re.search(r"(\d{4}-\d{2}-\d{2})", latest)
        price_date = date.fromisoformat(m.group(1)) if m else date.today()
        with open(latest, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                rec = {"productId": int(row["productId"]), "subTypeName": row["printing"]}
                for fld in PRICE_FIELDS:
                    rec[fld] = float(row[fld]) if row.get(fld) not in (None, "") else None
                price_rows.append(rec)
    else:
        print("  Note: no prices CSV found – matching without prices")
    return groups, products, price_rows, price_date


# ---- Outputs -------------------------------------------------------------------


def _value(m, field_="marketPrice"):
    price = m.price.get(field_)
    return round(price * m.quantity, 2) if price is not None and m.quantity else 0.0


def write_matches_csv(matches, path, tcg):
    cols = ["checklist_tab", "row", "name", "number", "detail", "variant", "owned",
            "confidence", "method", "tcgplayer_product_id", "tcgplayer_name", "tcgplayer_set",
            "tcgplayer_number", "printing", "market_price", "low_price", "value", "score", "note"]
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for m in matches:
            p = m.product or {}
            w.writerow([m.card.tab, m.card.row, m.card.name, m.card.number, m.card.detail,
                        m.variant, m.quantity, m.confidence, m.method, p.get("productId", ""),
                        p.get("name", ""), tcg.groups[p["_group"]]["name"] if p else "",
                        tsp.extended(p, "Number") if p else "", m.printing or "",
                        m.price.get("marketPrice", ""), m.price.get("lowPrice", ""),
                        _value(m) or "", m.score or "", m.note])


def write_report(path, matches, tab_order, variants_by_tab, tcg, price_date, workbook_path,
                 tab_generation):
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    money = '"$"#,##0.00'
    bold = Font(bold=True)
    head_fill = PatternFill("solid", fgColor="DDEBF7")
    grey = Font(italic=True, color="808080")
    link = Font(color="0563C1", underline="single")

    by_tab = defaultdict(list)
    for m in matches:
        by_tab[m.card.tab].append(m)

    wb = openpyxl.Workbook()
    summary = wb.active
    summary.title = "Summary"
    review = wb.create_sheet("Needs Review")
    allc = wb.create_sheet("All Cards")
    top = wb.create_sheet("Top Cards")

    def header(ws, cols, widths=None):
        ws.append(cols)
        for c in ws[1]:
            c.font, c.fill = bold, head_fill
            c.alignment = Alignment(wrap_text=True, vertical="top")
        ws.freeze_panes = "A2"
        for i, w in enumerate(widths or [], 1):
            ws.column_dimensions[get_column_letter(i)].width = w

    # Per-tab sheets, mirroring the checklist
    used_titles = {"Summary", "Needs Review", "All Cards", "Top Cards"}
    tab_sheet = {}
    tab_totals = {}
    for tab in tab_order:
        title = tab[:31]
        while title in used_titles:
            title = title[:29] + "_" + str(len(used_titles) % 10)
        used_titles.add(title)
        tab_sheet[tab] = title
        ws = wb.create_sheet(title)
        variants = variants_by_tab.get(tab, [])
        cols = ["Name", "Number", "Rarity / Description"]
        for v in variants:
            cols += [f"{v} Owned", f"{v} Price"]
        cols += ["Owned Value", "TCGplayer Card", "TCGplayer Set", "Match"]
        header(ws, cols, [28, 10, 24] + [9, 11] * len(variants) + [12, 34, 26, 12])
        rows = defaultdict(dict)
        order = []
        for m in by_tab.get(tab, []):
            if m.card.key not in rows:
                order.append(m.card)
            rows[m.card.key][m.variant] = m
        # cards with every variant '-' still get a row
        owned = priced = 0
        value = approx = 0.0
        for card in order:
            ms = rows[card.key]
            line = [card.name, card.number, card.detail]
            main = sorted(ms.values(), key=lambda x: x.variant not in ("Unlimited", "Have"))
            first = next((x.product for x in main if x.product), None)
            row_value = 0.0
            for v in variants:
                m = ms.get(v)
                if m is None:
                    line += ["-", None]
                    continue
                price = m.price.get("marketPrice")
                line += [m.quantity or None, price]
                if m.quantity:
                    owned += m.quantity
                    if price is not None:
                        if m.confidence in CONFIDENT:
                            priced += m.quantity
                            value += price * m.quantity
                            row_value += price * m.quantity
                        else:
                            approx += price * m.quantity
            conf = sorted({x.confidence for x in ms.values()},
                          key=["unmatched", "low", "approximate", "medium", "high", "manual"].index)
            line += [round(row_value, 2) or None,
                     first["name"] if first else None,
                     tcg.groups[first["_group"]]["name"] if first else None,
                     conf[0] if conf else ""]
            ws.append(line)
            r = ws.max_row
            for i, v in enumerate(variants):
                cell = ws.cell(row=r, column=5 + 2 * i)
                cell.number_format = money
                m = ms.get(v)
                if m and m.confidence not in CONFIDENT:
                    cell.font = grey
            ws.cell(row=r, column=4 + 2 * len(variants)).number_format = money
            if first and first.get("url"):
                c = ws.cell(row=r, column=5 + 2 * len(variants))
                c.hyperlink, c.font = first["url"], link
        ws.auto_filter.ref = ws.dimensions
        tab_totals[tab] = (owned, priced, round(value, 2), round(approx, 2))

    # All Cards
    header(allc, ["Tab", "Name", "Number", "Rarity / Description", "Variant", "Owned",
                  "Market", "Low", "Mid", "High", "Direct Low", "Owned Value", "Confidence",
                  "TCGplayer Card", "TCGplayer Set", "Printing", "Note"],
           [24, 26, 9, 22, 11, 7, 10, 10, 10, 10, 10, 11, 11, 32, 26, 18, 40])
    for m in matches:
        p = m.product or {}
        pr = m.price
        allc.append([m.card.tab, m.card.name, m.card.number, m.card.detail, m.variant,
                     m.quantity or None, pr.get("marketPrice"), pr.get("lowPrice"),
                     pr.get("midPrice"), pr.get("highPrice"), pr.get("directLowPrice"),
                     _value(m) or None, m.confidence, p.get("name"),
                     tcg.groups[p["_group"]]["name"] if p else None, m.printing, m.note or None])
    for row in allc.iter_rows(min_row=2, min_col=7, max_col=12):
        for c in row:
            c.number_format = money
    allc.auto_filter.ref = allc.dimensions

    # Needs Review – owned cards first
    header(review, ["Tab", "Name", "Number", "Rarity / Description", "Variant", "Owned",
                    "Issue", "Best Guess", "Best Guess Set", "Product ID", "Note"],
           [24, 26, 9, 26, 11, 7, 14, 32, 26, 11, 50])
    issues = [m for m in matches if m.confidence not in ("high", "manual")
              or (m.product and m.printing is None)]
    tab_pos = {t: i for i, t in enumerate(tab_order)}
    issues.sort(key=lambda m: (0 if m.quantity else 1, -(m.quantity or 0),
                               tab_pos.get(m.card.tab, 0), m.card.row))
    for m in issues:
        p = m.product or {}
        issue = m.confidence if not (m.product and m.printing is None) else "no price"
        review.append([m.card.tab, m.card.name, m.card.number, m.card.detail, m.variant,
                       m.quantity or None, issue, p.get("name"),
                       tcg.groups[p["_group"]]["name"] if p else None, p.get("productId"),
                       m.note or None])
    review.auto_filter.ref = review.dimensions

    # Top cards
    header(top, ["Tab", "Name", "Number", "Variant", "Owned", "Market", "Owned Value",
                 "TCGplayer Card"], [24, 28, 9, 12, 7, 11, 12, 36])
    owned_m = [m for m in matches if m.quantity and m.confidence in CONFIDENT and m.price.get("marketPrice")]
    owned_m.sort(key=lambda m: -_value(m))
    for m in owned_m[:100]:
        top.append([m.card.tab, m.card.name, m.card.number, m.variant, m.quantity,
                    m.price.get("marketPrice"), _value(m), m.product["name"]])
    for row in top.iter_rows(min_row=2, min_col=6, max_col=7):
        for c in row:
            c.number_format = money

    # Summary
    tot_owned = sum(t[0] for t in tab_totals.values())
    tot_priced = sum(t[1] for t in tab_totals.values())
    tot_value = round(sum(t[2] for t in tab_totals.values()), 2)
    tot_approx = round(sum(t[3] for t in tab_totals.values()), 2)
    lines = [
        ("Collection value (TCGplayer market price)", tot_value, money),
        ("Additional value from approximate / low-confidence matches", tot_approx, money),
        ("Cards owned (all variants)", tot_owned, "#,##0"),
        ("Cards owned with a confident price", tot_priced, "#,##0"),
        ("Prices as of", price_date.isoformat() if price_date else "", None),
        ("Report generated", datetime.now().strftime("%Y-%m-%d %H:%M"), None),
        ("Checklist workbook", str(workbook_path), None),
    ]
    summary.column_dimensions["A"].width = 52
    summary.column_dimensions["B"].width = 18
    for label, val, fmt in lines:
        summary.append([label, val])
        if fmt:
            summary.cell(row=summary.max_row, column=2).number_format = fmt
    summary["A1"].font = summary["B1"].font = Font(bold=True, size=13)
    summary.append([])
    by_gen = defaultdict(float)
    for tab, t in tab_totals.items():
        by_gen[tab_generation.get(tab, 0)] += t[2]
    summary.append(["Value by generation"])
    summary.cell(row=summary.max_row, column=1).font = bold
    for gen in sorted(by_gen, key=lambda g: (g == 0, g)):
        summary.append([f"Generation {gen}" if gen else "Mixed / other", round(by_gen[gen], 2)])
        summary.cell(row=summary.max_row, column=2).number_format = money
    summary.append([])
    start = summary.max_row + 1
    summary.append(["Checklist Tab", "Market Value", "Owned", "Priced", "Approx. Extra", "Generation"])
    for c in summary[start]:
        c.font, c.fill = bold, head_fill
    for col, w in zip("CDEF", (9, 9, 13, 11)):
        summary.column_dimensions[col].width = w
    for tab in tab_order:
        owned, priced, value, approx = tab_totals.get(tab, (0, 0, 0, 0))
        summary.append([tab, value, owned, priced, approx or None, tab_generation.get(tab)])
        r = summary.max_row
        c = summary.cell(row=r, column=1)
        c.hyperlink, c.font = f"#'{tab_sheet[tab]}'!A1", link
        summary.cell(row=r, column=2).number_format = money
        summary.cell(row=r, column=5).number_format = money

    tmp = Path(str(path) + ".tmp")
    wb.save(tmp)
    try:
        os.replace(tmp, path)
        return path
    except PermissionError:  # the report is open in Excel
        alt = Path(path).with_name(f"{Path(path).stem} {datetime.now():%Y-%m-%d %H%M}.xlsx")
        os.replace(tmp, alt)
        print(f"  Note: {Path(path).name} is open in Excel – saved as {alt.name} instead")
        return alt


# ---- Main entry point ------------------------------------------------------------


def run(workbook_path, found_groups, products_by_group, price_rows, price_date, database_url=None,
        dupes_path=None):
    started = time.time()
    workbook_path = Path(workbook_path)
    if not workbook_path.exists():
        print(f"Collection: workbook not found: {workbook_path}")
        return None
    print(f"Collection: reading {workbook_path.name}...")
    try:
        cards, tab_order, variants_by_tab, version = read_checklist(workbook_path)
    except (PermissionError, OSError) as e:
        print(f"Collection: couldn't read the workbook ({e}) – skipping the collection step today")
        return None
    tcg = TcgData(found_groups, products_by_group, price_rows)
    mapping = load_mapping(tcg, tab_order)
    overrides = load_overrides()
    matches = match_cards(cards, tcg, mapping, overrides)

    tab_generation = {}
    for tab in tab_order:
        gids = mapping.get(tab, ([], True))[0]
        gens = [tcg.groups[g]["generation"] for g in gids]
        tab_generation[tab] = gens[0] if gens else 0

    tsp.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    write_matches_csv(matches, MATCHES_FILE, tcg)
    report = write_report(REPORT_FILE, matches, tab_order, variants_by_tab, tcg, price_date,
                          workbook_path, tab_generation)

    owned = [m for m in matches if m.quantity]
    conf = Counter(m.confidence for m in owned)
    value = sum(_value(m) for m in owned if m.confidence in CONFIDENT)
    print(f"Collection: {len(cards)} checklist cards in {len(tab_order)} tabs; "
          f"{sum(m.quantity for m in owned)} owned")
    print("  Owned card matches: " + ", ".join(f"{k} {v}" for k, v in conf.most_common()))
    print(f"  Collection value: ${value:,.2f} – {Path(report).name}")

    if database_url:
        import collection_db
        collection_db.sync(database_url, cards, matches, price_date or date.today(), version,
                           value, conf)
        print("  Collection loaded into the database")
    if dupes_path:
        try:
            run_dupes(dupes_path, tcg, mapping, overrides, matches, price_date, database_url)
        except Exception as e:  # the main collection is already saved
            print(f"Duplicates: step failed ({type(e).__name__}: {e}) – the unique collection was still saved")
    print(f"Collection: done in {time.time() - started:.0f} seconds")
    return report


def _ownership_keys(m):
    """What identifies a card for the unique-vs-duplicates comparison."""
    keys = {("checklist", m.card.key, m.variant)}
    if m.product and m.confidence in CONFIDENT:
        keys.add(("product", m.product["productId"], m.printing or ""))
    return keys


def find_orphans(dupe_matches, unique_matches):
    """Duplicates (quantity > 0) with no unique-collection record of that card and variant."""
    have = set()
    for m in unique_matches:
        if m.quantity:
            have |= _ownership_keys(m)
    return [m for m in dupe_matches if m.quantity and not (_ownership_keys(m) & have)]


def run_dupes(dupes_path, tcg, mapping, overrides, unique_matches, price_date, database_url):
    """Read the duplicates checklist, value it separately and list cards missing from the unique one."""
    dupes_path = Path(dupes_path)
    if not dupes_path.exists():
        print(f"Duplicates: workbook not found: {dupes_path}")
        return
    print(f"Duplicates: reading {dupes_path.name}...")
    cards, tab_order, _, version = read_checklist(dupes_path)
    dmapping = load_mapping(tcg, tab_order)
    matches = match_cards(cards, tcg, dmapping, overrides)
    tsp.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    write_matches_csv(matches, DUPES_MATCHES_FILE, tcg)
    owned = [m for m in matches if m.quantity]
    value = sum(_value(m) for m in owned if m.confidence in CONFIDENT)
    orphans = find_orphans(matches, unique_matches)
    write_matches_csv(orphans, DUPES_ORPHANS_FILE, tcg)
    print(f"Duplicates: {len(cards)} checklist cards in {len(tab_order)} tabs; "
          f"{sum(m.quantity for m in owned)} duplicate copies")
    print("  Duplicate card matches: " + ", ".join(
        f"{k} {v}" for k, v in Counter(m.confidence for m in owned).most_common()))
    print(f"  Duplicates value: ${value:,.2f} – {DUPES_MATCHES_FILE.name}")
    print(f"  Duplicates with no unique-collection record: {len(orphans)} – {DUPES_ORPHANS_FILE.name}")
    if database_url:
        import collection_db
        collection_db.sync_dupes(database_url, cards, matches, price_date or date.today(), version, value)
        print("  Duplicates loaded into the database")


def main():
    wb_path = os.environ.get("TCG_WORKBOOK_PATH") or tsp.CONFIG.get("workbookPath", "")
    if len(sys.argv) > 1:
        wb_path = sys.argv[1]
    if not wb_path:
        sys.exit("Set workbookPath in .env (or pass the workbook path as an argument).")
    groups, products, price_rows, price_date = load_cached_tcg()
    dupes_path = os.environ.get("TCG_DUPES_WORKBOOK_PATH") or tsp.CONFIG.get("dupesWorkbookPath", "")
    if len(sys.argv) > 2:
        dupes_path = sys.argv[2]
    run(wb_path, groups, products, price_rows, price_date, tsp.DATABASE_URL or None,
        dupes_path=dupes_path or None)


if __name__ == "__main__":
    main()
