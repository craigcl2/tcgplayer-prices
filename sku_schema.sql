-- =====================================================================
-- Condition prices (SKU level) – PostgreSQL 15+
-- Run once, after schema.sql (pgAdmin Query Tool or Supabase SQL Editor).
-- Safe to re-run: it only creates what doesn't exist yet.
--
-- A SKU is a card x printing x condition (Near Mint, Lightly Played, ...).
-- sku_prices has one row per SKU per day, and only when TCGplayer has
-- price data for that SKU on that day. skus lists every SKU that has had
-- a price. The existing product-level prices table is unchanged.
-- =====================================================================

set search_path to tcgplayer, public;


create table if not exists conditions (
    condition_id   smallint primary key,    -- TCGplayer conditionId
    name           text not null,           -- 'Near Mint'
    abbreviation   text,                    -- 'NM'
    display_order  smallint
);

insert into conditions (condition_id, name, abbreviation, display_order) values
    (1, 'Near Mint', 'NM', 1),
    (2, 'Lightly Played', 'LP', 2),
    (3, 'Moderately Played', 'MP', 3),
    (4, 'Heavily Played', 'HP', 4),
    (5, 'Damaged', 'DM', 5),
    (6, 'Unopened', 'U', 6)
on conflict do nothing;


create table if not exists skus (
    sku_id       bigint   primary key,      -- TCGplayer skuId
    product_id   bigint   not null references cards,
    printing_id  smallint not null references printings,
    condition_id smallint not null references conditions
);

-- Earlier versions had a language_id column (always 1 = English, no lookup table); it was dropped
alter table skus drop column if exists language_id;

create index if not exists skus_product_idx on skus (product_id, printing_id, condition_id);


create table if not exists sku_prices (
    sku_id               bigint  not null references skus,
    price_date           date    not null,
    market_price         numeric(10,2),
    low_price            numeric(10,2),
    lowest_listing_price numeric(10,2),     -- low price plus the cheapest shipping
    lowest_shipping      numeric(10,2),
    direct_low_price     numeric(10,2),
    primary key (sku_id, price_date)        -- fast price history per SKU
);

create index if not exists sku_prices_date_brin on sku_prices using brin (price_date);

alter table import_runs add column if not exists sku_price_rows integer;


-- Latest day's condition prices with the card, printing and condition spelled out
create or replace view current_sku_prices with (security_invoker = true) as
select
    s.generation,
    s.set_id,
    s.name          as set_name,
    c.product_id,
    c.name,
    c.number,
    c.rarity,
    pr.name         as printing,
    cd.name         as condition,
    cd.abbreviation as condition_abbr,
    k.sku_id,
    sp.market_price,
    sp.low_price,
    sp.lowest_listing_price,
    sp.lowest_shipping,
    sp.direct_low_price,
    sp.price_date,
    c.url
from sku_prices sp
join skus       k  on k.sku_id       = sp.sku_id
join cards      c  on c.product_id   = k.product_id
join sets       s  on s.set_id       = c.set_id
join printings  pr on pr.printing_id = k.printing_id
join conditions cd on cd.condition_id = k.condition_id
where sp.price_date = (select max(price_date) from sku_prices);


-- How far to trust each latest-day market price, from the last 30 days of history.
-- Raw prices are untouched; the thresholds below are starting points to tune.
--   out_of_order  above a better condition of the same card and printing
--                 (big_inversion: by at least 20% and $1)
--   stale         market price unchanged over 20+ days with data
--   volatile      standard deviation over 10% of the average (includes steady trends)
--   sparse        prices on fewer than 20 of the last 30 days
--   wide_gap      low price under half or over 1.5x market, and at least $1 away
-- confidence: Low for a big inversion or two or more flags, Medium for one flag, else High.
-- capped_price is the market price, limited to the cheapest better condition's.
-- Filter by product_id where possible: unfiltered, it reads 30 days of every SKU.
create or replace view current_sku_price_confidence with (security_invoker = true) as
with latest as (
    select max(price_date) as price_date from import_runs
    where status = 'succeeded' and sku_price_rows > 0
)
select
    k.product_id, c.name, c.number, s.name as set_name, pr.name as printing,
    cd.name as condition, cd.abbreviation as condition_abbr, k.sku_id,
    sp.price_date, sp.market_price, sp.low_price,
    least(sp.market_price, b.better_price) as capped_price,
    h.days_priced,
    round(h.cv, 3) as volatility,
    f.out_of_order, f.big_inversion, f.stale, f.volatile, f.sparse, f.wide_gap,
    case
        when f.big_inversion or n.flags >= 2 then 'Low'
        when n.flags = 1 then 'Medium'
        else 'High'
    end as confidence
from latest
join sku_prices sp on sp.price_date = latest.price_date and sp.market_price is not null
join skus       k  on k.sku_id        = sp.sku_id
join cards      c  on c.product_id    = k.product_id
join sets       s  on s.set_id        = c.set_id
join printings  pr on pr.printing_id  = k.printing_id
join conditions cd on cd.condition_id = k.condition_id
cross join lateral (
    select count(*) as days_priced,
           min(x.market_price) = max(x.market_price) as unchanged,
           stddev_samp(x.market_price) / nullif(avg(x.market_price), 0) as cv
    from sku_prices x
    where x.sku_id = sp.sku_id
      and x.price_date > latest.price_date - 30 and x.price_date <= latest.price_date
      and x.market_price is not null
) h
cross join lateral (
    select min(bp.market_price) as better_price
    from skus bk
    join sku_prices bp on bp.sku_id = bk.sku_id and bp.price_date = sp.price_date
    where bk.product_id = k.product_id and bk.printing_id = k.printing_id
      and bk.condition_id < k.condition_id
) b
cross join lateral (
    select
        coalesce(sp.market_price > b.better_price, false) as out_of_order,
        coalesce(sp.market_price >= b.better_price * 1.2
                 and sp.market_price - b.better_price >= 1, false) as big_inversion,
        h.days_priced >= 20 and h.unchanged as stale,
        coalesce(h.cv > 0.10, false) as volatile,
        h.days_priced < 20 as sparse,
        coalesce((sp.low_price < sp.market_price * 0.5 or sp.low_price > sp.market_price * 1.5)
                 and abs(sp.low_price - sp.market_price) >= 1, false) as wide_gap
) f
cross join lateral (
    select f.out_of_order::int + f.stale::int + f.volatile::int
         + f.sparse::int + f.wide_gap::int as flags
) n;


alter table conditions enable row level security;
alter table skus       enable row level security;
alter table sku_prices enable row level security;
