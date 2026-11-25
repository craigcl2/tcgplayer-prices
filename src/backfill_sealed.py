"""
Backfill tcgplayer.sealed_prices from TCGCSV's daily price archive (https://tcgcsv.com).

The same archive files backfill_history.py reads for cards also hold prices for sealed products
(booster boxes, packs, theme decks ...). This script keeps only the Pokémon products that are
already in tcgplayer.sealed_products (loaded by the daily run), maps each subTypeName to a
printing_id exactly as db_load.py does, and inserts with "on conflict do nothing" – so rows from
the daily load always win and re-runs are safe. Sealed products that no longer exist in
TCGplayer's catalog aren't in sealed_products, so their history can't be loaded.

Requires:  python -m pip install py7zr "psycopg[binary]"   (the same as backfill_history.py)

Usage (Anaconda's python.exe):
    python backfill_sealed.py --start 2024-02-08 --end 2024-02-08 --dry-run   # counts only
    python backfill_sealed.py --start 2024-02-08 --end 2024-02-08             # one day
    python backfill_sealed.py                                                 # 2024-02-08 to yesterday

A day counts as loaded when sealed_prices already has rows for it (use --force to reprocess one;
existing prices still win). Nothing is written to import_runs, so the card backfill's bookkeeping
is untouched. Each archive file is downloaded to a temporary folder and deleted afterwards.
"""

import argparse
import shutil
import sys
import tempfile
import time
from datetime import date, timedelta

try:
    import psycopg
except ImportError:  # pragma: no cover
    raise SystemExit('Needs the PostgreSQL driver:  python -m pip install "psycopg[binary]"')

import backfill_history as bh
import db_load
import tcg_set_prices as tsp

SCHEMA = db_load.SCHEMA


def load_day(conn, day, groups, sealed_ids, dry_run=False):
    """Insert one day's sealed prices. Returns a dict of counts."""
    rows = {}                                  # (product_id, printing name) -> price tuple
    file_rows = 0
    for _group_id, results in groups:
        for pr in results:
            file_rows += 1
            if pr["productId"] in sealed_ids:
                rows[(pr["productId"], pr.get("subTypeName") or "")] = tuple(
                    pr.get(f) for f in bh.PRICE_FIELDS)
    counts = {"groups": len(groups), "file_rows": file_rows, "matched": len(rows),
              "products": len({k[0] for k in rows}), "inserted": 0, "existing": 0}
    if dry_run:
        return counts

    with conn.transaction(), conn.cursor() as cur:
        printing_ids = db_load._load_printings(cur, [], {name for _, name in rows})
        cur.execute(f"create temp table sealed_prices_in (like {SCHEMA}.sealed_prices) on commit drop")
        with cur.copy(
            "copy sealed_prices_in (product_id, printing_id, price_date, market_price, low_price, "
            "mid_price, high_price, direct_low_price) from stdin"
        ) as copy:
            for (pid, name), prices in rows.items():
                copy.write_row((pid, printing_ids[name], day, *prices))
        cur.execute(
            f"insert into {SCHEMA}.sealed_prices select * from sealed_prices_in "
            f"on conflict (product_id, printing_id, price_date) do nothing"
        )
        counts["inserted"] = cur.rowcount
    counts["existing"] = counts["matched"] - counts["inserted"]
    return counts


def parse_args():
    ap = argparse.ArgumentParser(description="Backfill tcgplayer.sealed_prices from the TCGCSV archive.")
    ap.add_argument("--start", type=date.fromisoformat, default=bh.FIRST_DAY,
                    help=f"first day (default {bh.FIRST_DAY})")
    ap.add_argument("--end", type=date.fromisoformat, default=date.today() - timedelta(days=1),
                    help="last day (default yesterday)")
    ap.add_argument("--delay", type=float, default=bh.DEFAULT_DELAY,
                    help=f"seconds to pause between downloads (default {bh.DEFAULT_DELAY:g})")
    ap.add_argument("--dry-run", action="store_true",
                    help="download and count, but write nothing to the database")
    ap.add_argument("--force", action="store_true",
                    help="process days even if sealed_prices already has rows for them")
    args = ap.parse_args()
    if args.start < bh.FIRST_DAY:
        ap.error(f"the archive starts on {bh.FIRST_DAY}")
    if args.end < args.start:
        ap.error("--end is before --start")
    return args


def main():
    args = parse_args()
    if not tsp.DATABASE_URL:
        sys.exit("Set databaseUrl in .env first.")

    with psycopg.connect(tsp.DATABASE_URL, autocommit=True) as conn:
        sealed_ids = {r[0] for r in conn.execute(f"select product_id from {SCHEMA}.sealed_products")}
        if not sealed_ids:
            sys.exit("tcgplayer.sealed_products is empty – run tcg_set_prices.py first.")
        loaded = {r[0] for r in conn.execute(f"select distinct price_date from {SCHEMA}.sealed_prices")}
        days = [args.start + timedelta(n) for n in range((args.end - args.start).days + 1)]
        todo = days if args.force else [d for d in days if d not in loaded]
        print(f"{len(sealed_ids)} sealed products in the database; {len(days)} days in range, "
              f"{len(days) - len(todo)} already loaded, {len(todo)} to do"
              f"{' (dry run)' if args.dry_run else ''}", flush=True)

        totals = {"inserted": 0, "existing": 0, "matched": 0}
        failures = in_a_row = 0
        for n, day in enumerate(todo):
            if n:
                time.sleep(args.delay)
            started = time.time()
            folder = tempfile.mkdtemp(prefix="tcgcsv_sealed_")
            try:
                path = bh.download(day, folder)
                groups = bh.read_price_files(path, day)
                if not groups:
                    raise ValueError(f"no category {bh.CATEGORY_ID} price files found in the archive")
                counts = load_day(conn, day, groups, sealed_ids, args.dry_run)
            except Exception as e:
                failures += 1
                in_a_row += 1
                print(f"{day}  FAILED – {type(e).__name__}: {e}", flush=True)
                if in_a_row >= bh.MAX_CONSECUTIVE_FAILURES:
                    sys.exit(f"Stopping after {in_a_row} failures in a row.")
                continue
            finally:
                shutil.rmtree(folder, ignore_errors=True)
            in_a_row = 0
            for k in totals:
                totals[k] += counts[k]
            print(f"{day}  {counts['groups']} sets, {counts['file_rows']} price rows, "
                  f"{counts['matched']} for {counts['products']} sealed products, "
                  f"{counts['inserted']} inserted, {counts['existing']} already present"
                  f"  ({time.time() - started:.0f}s)", flush=True)

        print(f"Done: {len(todo) - failures} days ok, {failures} failed; "
              f"{totals['inserted']} rows inserted", flush=True)


if __name__ == "__main__":
    main()
