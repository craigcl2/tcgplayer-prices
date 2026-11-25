-- =====================================================================
-- Sealed products (booster boxes, packs, theme decks, ...) – PostgreSQL 15+
-- Run once, after schema.sql (pgAdmin Query Tool or Supabase SQL Editor).
-- Safe to re-run: it only creates what doesn't exist yet.
--
-- Kept apart from cards and prices on purpose: sealed products have no
-- number, rarity or condition, and the checklist matching only looks at
-- cards. sealed_prices has the same shape as prices (one row per product
-- x printing x day; sealed products come back as 'Normal').
-- =====================================================================

set search_path to tcgplayer, public;


create table if not exists sealed_products (
    product_id      bigint  primary key,    -- TCGplayer productId
    set_id          integer not null references sets,   -- TCGplayer groupId
    name            text    not null,
    clean_name      text,
    image_url       text,
    url             text,                   -- TCGplayer product page
    is_presale      boolean not null default false,
    presale_release_date date,
    extended_data   jsonb,                  -- TCGplayer extendedData, unchanged
    modified_on     timestamptz,
    updated_at      timestamptz not null default now()
);

create index if not exists sealed_products_set_idx  on sealed_products (set_id);
create index if not exists sealed_products_name_idx on sealed_products (lower(name));


create table if not exists sealed_prices (
    product_id        bigint   not null references sealed_products,
    printing_id       smallint not null references printings,
    price_date        date     not null,
    market_price      numeric(10,2),
    low_price         numeric(10,2),
    mid_price         numeric(10,2),
    high_price        numeric(10,2),
    direct_low_price  numeric(10,2),
    primary key (product_id, printing_id, price_date)
);

create index if not exists sealed_prices_date_brin on sealed_prices using brin (price_date);

alter table import_runs add column if not exists sealed_price_rows integer;


-- Latest day's sealed prices with the set spelled out
create or replace view current_sealed_prices with (security_invoker = true) as
select
    s.generation,
    s.set_id,
    s.name          as set_name,
    sp.product_id,
    sp.name,
    pr.name         as printing,
    p.market_price,
    p.low_price,
    p.mid_price,
    p.high_price,
    p.direct_low_price,
    p.price_date,
    sp.image_url,
    sp.url
from sealed_prices p
join sealed_products sp on sp.product_id  = p.product_id
join sets            s  on s.set_id       = sp.set_id
join printings       pr on pr.printing_id = p.printing_id
where p.price_date = (select max(price_date) from sealed_prices);


alter table sealed_products enable row level security;
alter table sealed_prices   enable row level security;
