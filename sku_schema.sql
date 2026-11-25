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


alter table conditions enable row level security;
alter table skus       enable row level security;
alter table sku_prices enable row level security;
