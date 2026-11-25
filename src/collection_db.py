"""
Load the checklist collection into the "collection" schema (see collection_schema.sql).
Called by collection.py when databaseUrl is set in .env. Everything happens in one
transaction: if anything fails, the database is left as it was.
"""

from datetime import date

try:
    import psycopg
except ImportError:  # pragma: no cover
    raise SystemExit('The database load needs the PostgreSQL driver: python -m pip install "psycopg[binary]"')

CONFIDENT = {"manual", "high", "medium"}


def _copy(cur, table, columns, rows):
    with cur.copy(f"copy {table} ({', '.join(columns)}) from stdin") as copy:
        for row in rows:
            copy.write_row(row)


def sync(database_url, cards, matches, price_date, version, market_value, confidence_counts):
    today = date.today()
    with psycopg.connect(database_url, autocommit=True) as conn:
        with conn.transaction(), conn.cursor() as cur:
            cur.execute("select name, printing_id from tcgplayer.printings")
            printing_ids = dict(cur.fetchall())

            cur.execute("select card_key, variant, quantity from collection.holdings")
            old = {(k, v): q for k, v, q in cur.fetchall()}

            cur.execute("delete from collection.card_matches")
            cur.execute("delete from collection.checklist_cards")
            _copy(cur, "collection.checklist_cards",
                  ("card_key", "tab", "row_number", "name", "set_name", "number", "card_type",
                   "hp", "stage", "detail_label", "detail", "workbook_version"),
                  ((c.key, c.tab, c.row, c.name, c.set_name or None,
                    None if c.number is None else str(c.number),
                    None if c.card_type is None else str(c.card_type),
                    None if c.hp is None else str(c.hp),
                    None if c.stage is None else str(c.stage),
                    c.label or None, c.detail or None, version) for c in cards))
            _copy(cur, "collection.card_matches",
                  ("card_key", "variant", "product_id", "printing_id", "confidence", "method",
                   "score", "note"),
                  ((m.card.key, m.variant, m.product["productId"] if m.product else None,
                    printing_ids.get(m.printing) if m.printing else None, m.confidence,
                    m.method or None, m.score or None, m.note or None) for m in matches))

            new = {}
            for m in matches:
                if m.quantity:
                    new[(m.card.key, m.variant)] = new.get((m.card.key, m.variant), 0) + m.quantity
            changes = [(today, k, v, old.get((k, v), 0), new.get((k, v), 0))
                       for (k, v) in set(old) | set(new) if old.get((k, v), 0) != new.get((k, v), 0)]
            for row in changes:
                cur.execute(
                    """insert into collection.holdings_history
                           (changed_on, card_key, variant, old_quantity, new_quantity)
                       values (%s, %s, %s, %s, %s)
                       on conflict (changed_on, card_key, variant)
                       do update set new_quantity = excluded.new_quantity""", row)
            cur.execute("delete from collection.holdings")
            _copy(cur, "collection.holdings", ("card_key", "variant", "quantity"),
                  ((k, v, q) for (k, v), q in new.items()))

            owned = [m for m in matches if m.quantity]
            priced = [m for m in owned if m.confidence in CONFIDENT and m.price.get("marketPrice") is not None]
            low_value = sum((m.price.get("lowPrice") or 0) * m.quantity for m in priced)
            cur.execute(
                """insert into collection.valuations
                       (valuation_date, cards_owned, cards_priced, market_value, low_value, unmatched_owned)
                   values (%s, %s, %s, %s, %s, %s)
                   on conflict (valuation_date) do update set
                       cards_owned = excluded.cards_owned, cards_priced = excluded.cards_priced,
                       market_value = excluded.market_value, low_value = excluded.low_value,
                       unmatched_owned = excluded.unmatched_owned, loaded_at = now()""",
                (price_date, sum(m.quantity for m in owned), sum(m.quantity for m in priced),
                 round(market_value, 2), round(low_value, 2),
                 sum(m.quantity for m in owned) - sum(m.quantity for m in priced)))
    return len(changes)


def sync_dupes(database_url, cards, matches, price_date, version, market_value):
    """Load the duplicates checklist into the dupe_* tables (same shape as the unique ones)."""
    today = date.today()
    with psycopg.connect(database_url, autocommit=True) as conn:
        with conn.transaction(), conn.cursor() as cur:
            cur.execute("select name, printing_id from tcgplayer.printings")
            printing_ids = dict(cur.fetchall())
            cur.execute("select card_key, variant, quantity from collection.dupe_holdings")
            old = {(k, v): q for k, v, q in cur.fetchall()}

            cur.execute("delete from collection.dupe_matches")
            cur.execute("delete from collection.dupe_cards")
            _copy(cur, "collection.dupe_cards",
                  ("card_key", "tab", "row_number", "name", "set_name", "number", "card_type",
                   "hp", "stage", "detail_label", "detail", "workbook_version"),
                  ((c.key, c.tab, c.row, c.name, c.set_name or None,
                    None if c.number is None else str(c.number),
                    None if c.card_type is None else str(c.card_type),
                    None if c.hp is None else str(c.hp),
                    None if c.stage is None else str(c.stage),
                    c.label or None, c.detail or None, version) for c in cards))
            _copy(cur, "collection.dupe_matches",
                  ("card_key", "variant", "product_id", "printing_id", "confidence", "method",
                   "score", "note"),
                  ((m.card.key, m.variant, m.product["productId"] if m.product else None,
                    printing_ids.get(m.printing) if m.printing else None, m.confidence,
                    m.method or None, m.score or None, m.note or None) for m in matches))

            new = {}
            for m in matches:
                if m.quantity:
                    new[(m.card.key, m.variant)] = new.get((m.card.key, m.variant), 0) + m.quantity
            for k, v in set(old) | set(new):
                o, n = old.get((k, v), 0), new.get((k, v), 0)
                if o != n:
                    cur.execute(
                        """insert into collection.dupe_holdings_history
                               (changed_on, card_key, variant, old_quantity, new_quantity)
                           values (%s, %s, %s, %s, %s)
                           on conflict (changed_on, card_key, variant)
                           do update set new_quantity = excluded.new_quantity""", (today, k, v, o, n))
            cur.execute("delete from collection.dupe_holdings")
            _copy(cur, "collection.dupe_holdings", ("card_key", "variant", "quantity"),
                  ((k, v, q) for (k, v), q in new.items()))

            owned = [m for m in matches if m.quantity]
            priced = [m for m in owned if m.confidence in CONFIDENT and m.price.get("marketPrice") is not None]
            low_value = sum((m.price.get("lowPrice") or 0) * m.quantity for m in priced)
            cur.execute(
                """insert into collection.dupe_valuations
                       (valuation_date, copies, copies_priced, market_value, low_value, unmatched_copies)
                   values (%s, %s, %s, %s, %s, %s)
                   on conflict (valuation_date) do update set
                       copies = excluded.copies, copies_priced = excluded.copies_priced,
                       market_value = excluded.market_value, low_value = excluded.low_value,
                       unmatched_copies = excluded.unmatched_copies, loaded_at = now()""",
                (price_date, sum(m.quantity for m in owned), sum(m.quantity for m in priced),
                 round(market_value, 2), round(low_value, 2),
                 sum(m.quantity for m in owned) - sum(m.quantity for m in priced)))
