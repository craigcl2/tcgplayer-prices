"""
Backfill tcgplayer.prices from TCGCSV's daily price archive (https://tcgcsv.com).

TCGplayer has no price-history endpoint, but TCGCSV has archived its daily prices since
2024-02-08, one 7z file per day:
    https://tcgcsv.com/archive/tcgplayer/prices-YYYY-MM-DD.ppmd.7z
Each file holds <date>/<categoryId>/<groupId>/prices JSON files. This script keeps only
category 3 (Pokémon) and only products that are already in tcgplayer.cards, maps each
subTypeName to a printing_id exactly as db_load.py does, and inserts with
"on conflict do nothing" – so rows from the daily load always win and re-runs are safe.

Requires:  python -m pip install py7zr "psycopg[binary]"

Usage (Anaconda's python.exe):
    python backfill_history.py --start 2024-02-08 --end 2024-02-08 --dry-run   # counts only
    python backfill_history.py --start 2024-02-08 --end 2024-02-08             # one day
    python backfill_history.py                                                 # 2024-02-08 to yesterday

Each day is logged in import_runs (message starts with "backfill"). Days that already have a
succeeded import_runs row are skipped (use --force to reprocess one; existing prices still win).
The archive file is downloaded to a temporary folder and deleted afterwards. Set
`contact = you@example.com` in .env if you want the User-Agent to include a way to reach you.
"""

import argparse
import re
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

try:
    import psycopg
except ImportError:  # pragma: no cover
    raise SystemExit('Needs the PostgreSQL driver:  python -m pip install "psycopg[binary]"')
try:
    import py7zr
except ImportError:  # pragma: no cover
    raise SystemExit("Needs py7zr to read the .7z archives:  python -m pip install py7zr")

import db_load
import tcg_set_prices as tsp

SCHEMA = db_load.SCHEMA
ARCHIVE_URL = "https://tcgcsv.com/archive/tcgplayer/prices-{day}.ppmd.7z"
FIRST_DAY = date(2024, 2, 8)
CATEGORY_ID = 3                      # Pokémon
DEFAULT_DELAY = 3.0                  # seconds between downloads
MAX_CONSECUTIVE_FAILURES = 5
RETRY_WAITS = (5, 20, 60)            # waits before retries on HTTP 429 / 5xx / network errors
PRICE_FIELDS = db_load.PRICE_FIELDS
MESSAGE_PREFIX = "backfill (tcgcsv archive)"


class ArchiveMissing(Exception):
    """TCGCSV has no archive file for that day (HTTP 404)."""


def user_agent():
    contact = tsp.CONFIG.get("contact", "").strip()
    ua = "tcgplayer-prices-backfill/1.0 (personal price-history project"
    return ua + (f"; contact: {contact})" if contact else ")")


# ---- Download and read -----------------------------------------------------------


def download(day, folder):
    """Download one day's archive into folder; returns the file path."""
    url = ARCHIVE_URL.format(day=day.isoformat())
    dest = Path(folder) / f"prices-{day.isoformat()}.ppmd.7z"
    req = urllib.request.Request(url, headers={"User-Agent": user_agent()})
    for attempt in range(len(RETRY_WAITS) + 1):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as out:
                shutil.copyfileobj(resp, out, 1 << 20)
            return dest
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise ArchiveMissing(f"no archive file for {day} (HTTP 404)") from None
            if e.code not in (429, 500, 502, 503, 504) or attempt == len(RETRY_WAITS):
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == len(RETRY_WAITS):
                raise
        time.sleep(RETRY_WAITS[attempt])


def read_price_files(archive_path, day):
    """Category-3 price rows from one archive: [(group_id, [price dicts])].
    Only the Pokémon files are extracted, into a subfolder next to the archive."""
    import json
    pattern = re.compile(rf"(?:\./)?{re.escape(day.isoformat())}/{CATEGORY_ID}/(\d+)/prices(?:\.json)?")
    out_dir = Path(archive_path).parent / "extracted"
    groups = []
    with py7zr.SevenZipFile(archive_path) as z:
        wanted = {}
        for name in z.getnames():
            m = pattern.fullmatch(name.replace("\\", "/"))
            if m:
                wanted[name] = int(m.group(1))
        if not wanted:
            return groups
        z.extract(path=out_dir, targets=list(wanted))
    for name, group_id in wanted.items():
        with open(out_dir / name, encoding="utf-8") as f:
            payload = json.load(f)
        if payload.get("success") is False:
            continue
        groups.append((group_id, payload.get("results") or []))
    return groups


# ---- Database --------------------------------------------------------------------


def load_day(conn, day, groups, card_ids, dry_run=False):
    """Insert one day's prices. Returns a dict of counts."""
    rows = {}                                  # (product_id, printing name) -> price tuple
    file_rows = 0
    for _group_id, results in groups:
        for pr in results:
            file_rows += 1
            if pr["productId"] not in card_ids:
                continue                       # sealed product, or a card not in tcgplayer.cards
            rows[(pr["productId"], pr.get("subTypeName") or "")] = tuple(pr.get(f) for f in PRICE_FIELDS)
    counts = {"groups": len(groups), "file_rows": file_rows, "matched": len(rows),
              "cards": len({k[0] for k in rows}), "inserted": 0, "existing": 0}

    if dry_run:
        known = dict(conn.execute(f"select name, printing_id from {SCHEMA}.printings").fetchall())
        lower = {n.lower() for n in known}
        counts["new_printings"] = sorted({n for _, n in rows if n not in known and n.lower() not in lower})
        counts["existing"] = conn.execute(
            f"select count(*) from {SCHEMA}.prices where price_date = %s", (day,)).fetchone()[0]
        return counts

    with conn.transaction(), conn.cursor() as cur:
        printing_ids = db_load._load_printings(cur, [], {name for _, name in rows})
        cur.execute(f"create temp table prices_in (like {SCHEMA}.prices) on commit drop")
        with cur.copy(
            "copy prices_in (product_id, printing_id, price_date, market_price, low_price, "
            "mid_price, high_price, direct_low_price) from stdin"
        ) as copy:
            for (pid, name), prices in rows.items():
                copy.write_row((pid, printing_ids[name], day, *prices))
        cur.execute(
            f"insert into {SCHEMA}.prices select * from prices_in "
            f"on conflict (product_id, printing_id, price_date) do nothing"
        )
        counts["inserted"] = cur.rowcount
    counts["existing"] = counts["matched"] - counts["inserted"]
    return counts


def start_run(conn, day):
    return conn.execute(
        f"insert into {SCHEMA}.import_runs (price_date, message) values (%s, %s) returning run_id",
        (day, MESSAGE_PREFIX + " – started"),
    ).fetchone()[0]


def finish_run(conn, run_id, counts):
    message = (f"{MESSAGE_PREFIX}: {counts['file_rows']} Pokémon price rows, {counts['matched']} for "
               f"known cards, {counts['inserted']} inserted, {counts['existing']} already present")
    conn.execute(
        f"""update {SCHEMA}.import_runs set status = 'succeeded', finished_at = now(),
                sets_loaded = %s, cards_loaded = %s, price_rows = %s, message = %s
            where run_id = %s""",
        (counts["groups"], counts["cards"], counts["inserted"], message, run_id),
    )


def fail_run(conn, run_id, error):
    try:
        conn.execute(
            f"update {SCHEMA}.import_runs set status = 'failed', finished_at = now(), "
            f"message = %s where run_id = %s",
            (f"{MESSAGE_PREFIX} – {type(error).__name__}: {error}"[:2000], run_id),
        )
    except Exception:
        pass  # connection is gone – the run stays 'running'


# ---- Main ------------------------------------------------------------------------


def parse_args():
    ap = argparse.ArgumentParser(description="Backfill tcgplayer.prices from the TCGCSV archive.")
    ap.add_argument("--start", type=date.fromisoformat, default=FIRST_DAY,
                    help=f"first day (default {FIRST_DAY})")
    ap.add_argument("--end", type=date.fromisoformat, default=date.today() - timedelta(days=1),
                    help="last day (default yesterday)")
    ap.add_argument("--delay", type=float, default=DEFAULT_DELAY,
                    help=f"seconds to pause between downloads (default {DEFAULT_DELAY:g})")
    ap.add_argument("--dry-run", action="store_true",
                    help="download and count, but write nothing to the database")
    ap.add_argument("--force", action="store_true",
                    help="process days even if import_runs already shows them as loaded")
    args = ap.parse_args()
    if args.start < FIRST_DAY:
        ap.error(f"the archive starts on {FIRST_DAY}")
    if args.end < args.start:
        ap.error("--end is before --start")
    return args


def main():
    args = parse_args()
    if not tsp.DATABASE_URL:
        sys.exit("Set databaseUrl in .env first.")

    with psycopg.connect(tsp.DATABASE_URL, autocommit=True) as conn:
        card_ids = {r[0] for r in conn.execute(f"select product_id from {SCHEMA}.cards")}
        if not card_ids:
            sys.exit("tcgplayer.cards is empty – run tcg_set_prices.py first.")
        loaded = {r[0] for r in conn.execute(
            f"select price_date from {SCHEMA}.import_runs where status = 'succeeded'")}
        days = [args.start + timedelta(n) for n in range((args.end - args.start).days + 1)]
        todo = days if args.force else [d for d in days if d not in loaded]
        print(f"{len(card_ids)} cards in the database; {len(days)} days in range, "
              f"{len(days) - len(todo)} already loaded, {len(todo)} to do"
              f"{' (dry run)' if args.dry_run else ''}")

        totals = {"inserted": 0, "existing": 0, "matched": 0}
        failures = in_a_row = 0
        for n, day in enumerate(todo):
            if n:
                time.sleep(args.delay)
            started = time.time()
            run_id = None if args.dry_run else start_run(conn, day)
            folder = tempfile.mkdtemp(prefix="tcgcsv_")
            try:
                path = download(day, folder)
                groups = read_price_files(path, day)
                if not groups:
                    raise ValueError(f"no category {CATEGORY_ID} price files found in the archive")
                counts = load_day(conn, day, groups, card_ids, args.dry_run)
                if run_id:
                    finish_run(conn, run_id, counts)
            except Exception as e:
                failures += 1
                in_a_row += 1
                if run_id:
                    fail_run(conn, run_id, e)
                print(f"{day}  FAILED – {type(e).__name__}: {e}")
                if in_a_row >= MAX_CONSECUTIVE_FAILURES:
                    sys.exit(f"Stopping after {in_a_row} failures in a row.")
                continue
            finally:
                shutil.rmtree(folder, ignore_errors=True)
            in_a_row = 0
            for k in totals:
                totals[k] += counts[k]
            extra = f", new printings {counts['new_printings']}" if counts.get("new_printings") else ""
            print(f"{day}  {counts['groups']} sets, {counts['file_rows']} price rows, "
                  f"{counts['matched']} for {counts['cards']} known cards, "
                  f"{counts['inserted']} inserted, {counts['existing']} already present{extra}"
                  f"  ({time.time() - started:.0f}s)")

        print(f"Done: {len(todo) - failures} days ok, {failures} failed; "
              f"{totals['inserted']} rows inserted")


if __name__ == "__main__":
    main()
