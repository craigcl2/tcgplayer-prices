"""
Load one day's TCGplayer data into the "tcgplayer" schema in PostgreSQL
(see schema.sql). Called by tcg_set_prices.py when a databaseUrl is set in .env.

Requires the PostgreSQL driver:  python -m pip install "psycopg[binary]"

Each run:
  1. records a row in import_runs (status 'running')
  2. in one transaction, upserts generations, printings, sets and cards, and
     inserts the day's prices (re-running on the same day overwrites that day)
  3. marks the run 'succeeded' – or 'failed' with the error, leaving the
     database exactly as it was before the run
"""

import json
from datetime import datetime, timezone

try:
    import psycopg
except ImportError:  # pragma: no cover
    raise SystemExit(
        'The database load needs the PostgreSQL driver. Install it with:\n'
        '    python -m pip install "psycopg[binary]"'
    )

SCHEMA = "tcgplayer"


# ---- Value helpers ---------------------------------------------------------


def _timestamp(value):
    """'2023-09-14T15:30:29.917' -> timezone-aware datetime (UTC), or None."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value)[:19]).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _date(value):
    ts = _timestamp(value)
    return ts.date() if ts else None


def _extended(product, field):
    for item in product.get("extendedData") or []:
        if item.get("name") == field:
            return item.get("value")
    return None


# ---- Load steps ------------------------------------------------------------


def _load_generations(cur, groups):
    """Generations 1–10 are created by schema.sql; add placeholders for any new ones."""
    for gen in sorted({g["generation"] for g in groups}):
        cur.execute(
            f"insert into {SCHEMA}.generations (generation, region, series) "
            f"values (%s, 'Unknown', 'Unknown') on conflict do nothing",
            (gen,),
        )


def _load_printings(cur, printings, price_names):
    """Upsert TCGplayer's printing list and return {name: printing_id}.
    Printing names seen in prices but missing from the list get negative ids."""
    for p in printings:
        cur.execute(
            f"update {SCHEMA}.printings set name = %s, display_order = %s, modified_on = %s "
            f"where printing_id = %s",
            (p["name"], p.get("displayOrder"), _timestamp(p.get("modifiedOn")), p["printingId"]),
        )
        cur.execute(
            f"insert into {SCHEMA}.printings (printing_id, name, display_order, modified_on) "
            f"values (%s, %s, %s, %s) on conflict do nothing",
            (p["printingId"], p["name"], p.get("displayOrder"), _timestamp(p.get("modifiedOn"))),
        )

    cur.execute(f"select name, printing_id from {SCHEMA}.printings")
    ids = dict(cur.fetchall())
    by_lower = {name.lower(): pid for name, pid in ids.items()}

    for name in sorted(price_names):
        if name in ids:
            continue
        if name.lower() in by_lower:
            ids[name] = by_lower[name.lower()]
            continue
        cur.execute(f"select least(coalesce(min(printing_id), 0), 0) - 1 from {SCHEMA}.printings")
        new_id = cur.fetchone()[0]
        cur.execute(
            f"insert into {SCHEMA}.printings (printing_id, name) values (%s, %s)", (new_id, name)
        )
        ids[name] = by_lower[name.lower()] = new_id
        print(f'  Note: printing "{name}" isn\'t in TCGplayer\'s printing list – stored with id {new_id}')
    return ids


def _load_sets(cur, groups):
    for g in groups:
        grp = g["group"]
        cur.execute(
            f"""insert into {SCHEMA}.sets
                    (set_id, name, abbreviation, generation, release_date, sort_order,
                     is_supplemental, modified_on)
                values (%s, %s, %s, %s, %s, %s, %s, %s)
                on conflict (set_id) do update set
                    name = excluded.name, abbreviation = excluded.abbreviation,
                    generation = excluded.generation, release_date = excluded.release_date,
                    sort_order = excluded.sort_order, is_supplemental = excluded.is_supplemental,
                    modified_on = excluded.modified_on, updated_at = now()""",
            (
                grp["groupId"], grp["name"], grp.get("abbreviation"), g["generation"],
                _date(grp.get("publishedOn")), g["rank"], bool(grp.get("isSupplemental")),
                _timestamp(grp.get("modifiedOn")),
            ),
        )


CARD_COLUMNS = ("product_id", "set_id", "name", "clean_name", "number", "rarity", "image_url",
                "url", "is_presale", "presale_release_date", "extended_data", "modified_on")


def _load_cards(cur, groups, fetched):
    rows = {}
    for g, (products, _prices) in zip(groups, fetched):
        for p in products:
            presale = p.get("presaleInfo") or {}
            rows[p["productId"]] = (
                p["productId"], g["groupId"], p["name"], p.get("cleanName"),
                _extended(p, "Number"), _extended(p, "Rarity"), p.get("imageUrl"), p.get("url"),
                bool(presale.get("isPresale")), _date(presale.get("releasedOn")),
                json.dumps(p.get("extendedData") or []), _timestamp(p.get("modifiedOn")),
            )

    cols = ", ".join(CARD_COLUMNS)
    cur.execute(f"create temp table cards_in (like {SCHEMA}.cards including defaults) on commit drop")
    with cur.copy(f"copy cards_in ({cols}) from stdin") as copy:
        for row in rows.values():
            copy.write_row(row)

    updates = ", ".join(f"{c} = excluded.{c}" for c in CARD_COLUMNS[1:])
    changed = " or ".join(f"c.{c} is distinct from excluded.{c}" for c in CARD_COLUMNS[1:])
    cur.execute(
        f"""insert into {SCHEMA}.cards as c ({cols})
            select {cols} from cards_in
            on conflict (product_id) do update set {updates}, updated_at = now()
            where {changed}"""
    )
    return len(rows)


PRICE_FIELDS = ("marketPrice", "lowPrice", "midPrice", "highPrice", "directLowPrice")


def _load_prices(cur, groups, fetched, printing_ids, price_date):
    rows = {}
    for g, (products, prices) in zip(groups, fetched):
        card_ids = {p["productId"] for p in products}
        for pr in prices:
            if pr["productId"] not in card_ids:
                continue  # sealed product or other non-card item
            pid = printing_ids[pr.get("subTypeName") or ""]
            rows[(pr["productId"], pid)] = (
                pr["productId"], pid, price_date, *(pr.get(f) for f in PRICE_FIELDS)
            )

    cur.execute(f"create temp table prices_in (like {SCHEMA}.prices) on commit drop")
    with cur.copy(
        "copy prices_in (product_id, printing_id, price_date, market_price, low_price, "
        "mid_price, high_price, direct_low_price) from stdin"
    ) as copy:
        for row in rows.values():
            copy.write_row(row)

    cur.execute(
        f"""insert into {SCHEMA}.prices
            select * from prices_in
            on conflict (product_id, printing_id, price_date) do update set
                market_price = excluded.market_price, low_price = excluded.low_price,
                mid_price = excluded.mid_price, high_price = excluded.high_price,
                direct_low_price = excluded.direct_low_price"""
    )
    return len(rows)


# ---- Entry point -----------------------------------------------------------


def load(database_url, price_date, groups, fetched, printings):
    """Load everything for one day. Returns (sets, cards, price_rows); raises on failure."""
    with psycopg.connect(database_url, autocommit=True) as conn:
        run_id = conn.execute(
            f"insert into {SCHEMA}.import_runs (price_date) values (%s) returning run_id",
            (price_date,),
        ).fetchone()[0]
        try:
            with conn.transaction(), conn.cursor() as cur:
                price_names = {pr.get("subTypeName") or "" for _, prices in fetched for pr in prices}
                _load_generations(cur, groups)
                printing_ids = _load_printings(cur, printings, price_names)
                _load_sets(cur, groups)
                cards = _load_cards(cur, groups, fetched)
                price_rows = _load_prices(cur, groups, fetched, printing_ids, price_date)
            conn.execute(
                f"""update {SCHEMA}.import_runs set status = 'succeeded', finished_at = now(),
                        sets_loaded = %s, cards_loaded = %s, price_rows = %s
                    where run_id = %s""",
                (len(groups), cards, price_rows, run_id),
            )
            return len(groups), cards, price_rows
        except Exception as e:
            try:
                conn.execute(
                    f"update {SCHEMA}.import_runs set status = 'failed', finished_at = now(), "
                    f"message = %s where run_id = %s",
                    (f"{type(e).__name__}: {e}"[:2000], run_id),
                )
            except Exception:
                pass  # connection itself is gone – the run stays 'running'
            raise


# ---- Condition (SKU) prices ----------------------------------------------------


SKU_PRICE_COLUMNS = ("market_price", "low_price", "lowest_listing_price", "lowest_shipping",
                     "direct_low_price")


def load_skus(database_url, price_date, rows, conditions):
    """Load one day's condition prices (see sku_schema.sql). `rows` come from skus.build_rows.
    One transaction; re-running the same day replaces that day. Returns (sku_price_rows, skipped)."""
    with psycopg.connect(database_url, autocommit=True) as conn:
        with conn.transaction(), conn.cursor() as cur:
            for c in conditions:
                cur.execute(
                    f"""insert into {SCHEMA}.conditions (condition_id, name, abbreviation, display_order)
                        values (%s, %s, %s, %s)
                        on conflict (condition_id) do update set name = excluded.name,
                            abbreviation = excluded.abbreviation, display_order = excluded.display_order""",
                    (c["conditionId"], c["name"], c.get("abbreviation"), c.get("displayOrder")),
                )
            cur.execute(f"select printing_id from {SCHEMA}.printings")
            printing_ids = {r[0] for r in cur.fetchall()}
            cur.execute(f"select condition_id from {SCHEMA}.conditions")
            condition_ids = {r[0] for r in cur.fetchall()}
            cur.execute(f"select product_id from {SCHEMA}.cards")
            product_ids = {r[0] for r in cur.fetchall()}

            good = [r for r in rows if r["printingId"] in printing_ids
                    and r["conditionId"] in condition_ids and r["productId"] in product_ids]
            skipped = len(rows) - len(good)

            cur.execute("create temp table skus_in (like %s.skus) on commit drop" % SCHEMA)
            with cur.copy("copy skus_in (sku_id, product_id, printing_id, condition_id) "
                          "from stdin") as copy:
                for r in good:
                    copy.write_row((r["skuId"], r["productId"], r["printingId"], r["conditionId"]))
            cur.execute(f"insert into {SCHEMA}.skus select * from skus_in on conflict (sku_id) do nothing")

            cur.execute(f"delete from {SCHEMA}.sku_prices where price_date = %s", (price_date,))
            with cur.copy(f"copy {SCHEMA}.sku_prices (sku_id, price_date, {', '.join(SKU_PRICE_COLUMNS)}) "
                          f"from stdin") as copy:
                for r in good:
                    copy.write_row((r["skuId"], price_date, r["marketPrice"], r["lowPrice"],
                                    r["lowestListingPrice"], r["lowestShipping"], r["directLowPrice"]))
            cur.execute(
                f"""update {SCHEMA}.import_runs set sku_price_rows = %s
                    where run_id = (select max(run_id) from {SCHEMA}.import_runs
                                    where price_date = %s and status = 'succeeded')""",
                (len(good), price_date),
            )
    return len(good), skipped


# ---- Sealed products ---------------------------------------------------------------


SEALED_COLUMNS = ("product_id", "set_id", "name", "clean_name", "image_url", "url", "is_presale",
                  "presale_release_date", "extended_data", "modified_on")


def load_sealed(database_url, price_date, groups, sealed, fetched):
    """Load sealed products and today's prices for them (see sealed_schema.sql).
    `sealed` lines up with `groups`: the sealed-product list for each set. `fetched` is the same
    (products, prices) list load() gets; its price lists include the sealed items.
    One transaction; re-running the same day overwrites that day.
    Returns (products, price_rows, skipped_prices)."""
    with psycopg.connect(database_url, autocommit=True) as conn:
        with conn.transaction(), conn.cursor() as cur:
            cur.execute(f"select set_id from {SCHEMA}.sets")
            set_ids = {r[0] for r in cur.fetchall()}

            products, priced = {}, []
            for g, items, (_cards, prices) in zip(groups, sealed, fetched):
                if g["groupId"] not in set_ids:
                    continue
                ids = set()
                for p in items:
                    presale = p.get("presaleInfo") or {}
                    products[p["productId"]] = (
                        p["productId"], g["groupId"], p["name"], p.get("cleanName"), p.get("imageUrl"),
                        p.get("url"), bool(presale.get("isPresale")), _date(presale.get("releasedOn")),
                        json.dumps(p.get("extendedData") or []), _timestamp(p.get("modifiedOn")),
                    )
                    ids.add(p["productId"])
                priced += [pr for pr in prices if pr["productId"] in ids]

            cols = ", ".join(SEALED_COLUMNS)
            cur.execute(f"create temp table sealed_in (like {SCHEMA}.sealed_products including defaults) "
                        f"on commit drop")
            with cur.copy(f"copy sealed_in ({cols}) from stdin") as copy:
                for row in products.values():
                    copy.write_row(row)
            updates = ", ".join(f"{c} = excluded.{c}" for c in SEALED_COLUMNS[1:])
            cur.execute(
                f"""insert into {SCHEMA}.sealed_products ({cols}) select {cols} from sealed_in
                    on conflict (product_id) do update set {updates}, updated_at = now()"""
            )

            printing_ids = _load_printings(cur, [], {pr.get("subTypeName") or "" for pr in priced})
            rows = {}
            for pr in priced:
                pid = printing_ids[pr.get("subTypeName") or ""]
                rows[(pr["productId"], pid)] = (
                    pr["productId"], pid, price_date, *(pr.get(f) for f in PRICE_FIELDS)
                )

            cur.execute(f"create temp table sealed_prices_in (like {SCHEMA}.sealed_prices) on commit drop")
            with cur.copy(
                "copy sealed_prices_in (product_id, printing_id, price_date, market_price, low_price, "
                "mid_price, high_price, direct_low_price) from stdin"
            ) as copy:
                for row in rows.values():
                    copy.write_row(row)
            cur.execute(
                f"""insert into {SCHEMA}.sealed_prices select * from sealed_prices_in
                    on conflict (product_id, printing_id, price_date) do update set
                        market_price = excluded.market_price, low_price = excluded.low_price,
                        mid_price = excluded.mid_price, high_price = excluded.high_price,
                        direct_low_price = excluded.direct_low_price"""
            )
            cur.execute(
                f"""update {SCHEMA}.import_runs set sealed_price_rows = %s
                    where run_id = (select max(run_id) from {SCHEMA}.import_runs
                                    where price_date = %s and status = 'succeeded')""",
                (len(rows), price_date),
            )
    return len(products), len(rows), len(priced) - len(rows)
