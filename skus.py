"""
Condition prices: TCGplayer prices every card by SKU (card x printing x condition).

Two API steps, both batched where the API allows it:
  1. SKU catalog   catalog/products/{productId}/skus   one call per product (no batch form),
                   cached forever in .tcg_cache/skus.json, so it is a one-time cost plus new cards.
  2. SKU prices    pricing/sku/{skuId,skuId,...}       up to 250 SKUs per call, every day.

SKUs with no price data on a given day produce no row. The functions take an `api(path)` callable
(see tcg_set_prices.py) so this module has no settings or credentials of its own.
"""

import json
import time
from concurrent.futures import ThreadPoolExecutor

PRICE_FIELDS = ("marketPrice", "lowPrice", "lowestListingPrice", "lowestShipping", "directLowPrice")
# A SKU row is kept only if one of these has a value (a shipping cost alone isn't a price)
CHECK_FIELDS = ("marketPrice", "lowPrice", "lowestListingPrice", "directLowPrice")
PRICE_BATCH = 250          # SKUs per pricing call
CHUNK = 200                # products per progress/save step while building the catalog
MAX_FAILURES = 25          # stop a catalog run after this many failed calls


def load_conditions(api, cache_dir, category_id, max_age_days=7):
    """TCGplayer's condition list (Near Mint, Lightly Played, ...), cached like the printing list."""
    cache = cache_dir / "conditions.json"
    if cache.exists() and time.time() - cache.stat().st_mtime < max_age_days * 86400:
        return json.loads(cache.read_text())
    conditions = api(f"catalog/categories/{category_id}/conditions").get("results") or []
    cache_dir.mkdir(exist_ok=True)
    cache.write_text(json.dumps(conditions))
    return conditions


def load_catalog(cache_dir):
    """{productId (str): [[skuId, printingId, conditionId, languageId], ...]}"""
    f = cache_dir / "skus.json"
    return json.loads(f.read_text()) if f.exists() else {}


def _save_catalog(cache_dir, catalog):
    cache_dir.mkdir(exist_ok=True)
    tmp = cache_dir / "skus.json.tmp"
    tmp.write_text(json.dumps(catalog))
    tmp.replace(cache_dir / "skus.json")


def update_catalog(api, cache_dir, product_ids, limit=None, workers=4, log=print):
    """Fetch the SKU list for products not in the cache yet (at most `limit`, if given).
    Returns (catalog, fetched, still_missing). Failures are skipped and retried next run."""
    catalog = load_catalog(cache_dir)
    missing = [p for p in dict.fromkeys(product_ids) if str(p) not in catalog]
    todo = missing if limit is None else missing[:limit]
    if not todo:
        return catalog, 0, len(missing)

    def one(pid):
        try:
            data = api(f"catalog/products/{pid}/skus")
        except SystemExit:           # api() gives up with SystemExit after its retries
            return pid, None
        return pid, [[s["skuId"], s["printingId"], s["conditionId"], s.get("languageId")]
                     for s in data.get("results") or []]

    log(f"  SKU catalog: fetching {len(todo)} of {len(missing)} missing products...")
    fetched = failures = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for start in range(0, len(todo), CHUNK):
            for pid, skus in pool.map(one, todo[start:start + CHUNK]):
                if skus is None:
                    failures += 1
                else:
                    catalog[str(pid)] = skus
                    fetched += 1
            _save_catalog(cache_dir, catalog)
            if (start // CHUNK) % 5 == 4:
                log(f"    {fetched}/{len(todo)} products done")
            if failures >= MAX_FAILURES:
                log(f"  SKU catalog: {failures} failed calls – stopping; the rest will be retried next run")
                break
    return catalog, fetched, len(missing) - fetched


def fetch_prices(api, sku_ids, workers=4):
    """{skuId: price record} for the given SKUs, plus the number of failed batches."""
    ids = list(dict.fromkeys(sku_ids))
    batches = [ids[i:i + PRICE_BATCH] for i in range(0, len(ids), PRICE_BATCH)]

    def one(batch):
        try:
            return api("pricing/sku/" + ",".join(str(i) for i in batch)).get("results") or []
        except SystemExit:
            return None

    prices, failed = {}, 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for result in pool.map(one, batches):
            if result is None:
                failed += 1
                continue
            for r in result:
                prices[r["skuId"]] = r
    return prices, failed


def build_rows(product_info, catalog, prices):
    """One row per SKU that has price data. product_info: {productId: (set, name, number)} in
    the order the rows should come out. Rows are dicts with the DB ids and the price fields."""
    rows = []
    for pid, (set_name, name, number) in product_info.items():
        for sku_id, printing_id, condition_id, language_id in catalog.get(str(pid), []):
            pr = prices.get(sku_id)
            if not pr or all(pr.get(f) is None for f in CHECK_FIELDS):
                continue
            rows.append({
                "set": set_name, "productId": pid, "name": name, "number": number,
                "skuId": sku_id, "printingId": printing_id, "conditionId": condition_id,
                "languageId": language_id,
                **{f: pr.get(f) for f in PRICE_FIELDS},
            })
    return rows
