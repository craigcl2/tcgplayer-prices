-- =====================================================================
-- Your collection, from the checklist workbook – PostgreSQL 15+
-- Run once, after schema.sql (pgAdmin Query Tool or Supabase SQL Editor).
-- Safe to re-run: it only creates what doesn't exist yet.
--
-- Loaded by collection.py on each daily run. checklist_cards and
-- card_matches are rebuilt every run; holdings_history and valuations
-- accumulate, so you can see when cards were added and how the
-- collection's value changes over time.
-- =====================================================================

create schema if not exists collection;
set search_path to collection, tcgplayer, public;


-- One row per card listed in the checklist workbook
create table if not exists checklist_cards (
    card_key          text primary key,     -- 'Tab|Name|Number|Rarity or Description'
    tab               text not null,        -- checklist worksheet
    row_number        integer,              -- row in that worksheet (changes between versions)
    name              text not null,
    set_name          text,                 -- 'Set Name' column
    number            text,
    card_type         text,
    hp                text,
    stage             text,
    detail_label      text,                 -- 'Rarity', 'Description', …
    detail            text,
    workbook_version  text,
    loaded_at         timestamptz not null default now()
);


-- How each card × variant column maps to a TCGplayer product and printing
create table if not exists card_matches (
    card_key      text not null references checklist_cards on delete cascade,
    variant       text not null,            -- checklist column: 'Unlimited', 'Rev Holo', 'Have', …
    product_id    bigint,                   -- tcgplayer.cards.product_id (null = not matched)
    printing_id   smallint,                 -- tcgplayer.printings.printing_id
    confidence    text not null,            -- manual / high / medium / low / approximate / unmatched
    method        text,
    score         numeric(6,1),
    note          text,
    primary key (card_key, variant)
);

create index if not exists card_matches_product_idx on card_matches (product_id, printing_id);


-- What you own right now: one row per card × variant with quantity > 0
create table if not exists holdings (
    card_key    text not null,
    variant     text not null,
    quantity    integer not null check (quantity > 0),
    primary key (card_key, variant)
);


-- Every change to holdings, by the day it was noticed
create table if not exists holdings_history (
    changed_on    date not null,
    card_key      text not null,
    variant       text not null,
    old_quantity  integer not null,
    new_quantity  integer not null,
    primary key (changed_on, card_key, variant)
);


-- Collection totals, one row per day
create table if not exists valuations (
    valuation_date   date primary key,
    cards_owned      integer not null,      -- total quantity, all variants
    cards_priced     integer not null,      -- owned with a confident TCGplayer price
    market_value     numeric(12,2) not null,
    low_value        numeric(12,2),
    unmatched_owned  integer not null,
    loaded_at        timestamptz not null default now()
);


-- Everything you own with today's prices
create or replace view owned_cards with (security_invoker = true) as
select
    c.tab,
    c.name,
    c.number,
    c.detail,
    h.variant,
    h.quantity,
    m.confidence,
    tc.name          as tcgplayer_name,
    s.name           as tcgplayer_set,
    s.generation,
    pr.name          as printing,
    p.market_price,
    p.low_price,
    round(p.market_price * h.quantity, 2) as market_value,
    p.price_date,
    tc.url
from holdings h
join checklist_cards c         on c.card_key = h.card_key
left join card_matches m       on m.card_key = h.card_key and m.variant = h.variant
left join tcgplayer.cards tc   on tc.product_id = m.product_id
left join tcgplayer.sets s     on s.set_id = tc.set_id
left join tcgplayer.printings pr on pr.printing_id = m.printing_id
left join tcgplayer.prices p   on p.product_id = m.product_id
                              and p.printing_id = m.printing_id
                              and p.price_date = (select max(price_date)
                                                  from tcgplayer.import_runs
                                                  where status = 'succeeded');


alter table checklist_cards  enable row level security;
alter table card_matches     enable row level security;
alter table holdings         enable row level security;
alter table holdings_history enable row level security;
alter table valuations       enable row level security;



-- =====================================================================
-- Duplicates checklist (a second workbook, valued separately)
-- Same shape as the tables above; quantity = number of extra copies.
-- =====================================================================

create table if not exists dupe_cards (like checklist_cards including all);

create table if not exists dupe_matches (
    card_key      text not null references dupe_cards on delete cascade,
    variant       text not null,
    product_id    bigint,
    printing_id   smallint,
    confidence    text not null,
    method        text,
    score         numeric(6,1),
    note          text,
    primary key (card_key, variant)
);

create index if not exists dupe_matches_product_idx on dupe_matches (product_id, printing_id);

create table if not exists dupe_holdings (
    card_key    text not null,
    variant     text not null,
    quantity    integer not null check (quantity > 0),
    primary key (card_key, variant)
);

create table if not exists dupe_holdings_history (
    changed_on    date not null,
    card_key      text not null,
    variant       text not null,
    old_quantity  integer not null,
    new_quantity  integer not null,
    primary key (changed_on, card_key, variant)
);

create table if not exists dupe_valuations (
    valuation_date    date primary key,
    copies            integer not null,
    copies_priced     integer not null,
    market_value      numeric(12,2) not null,
    low_value         numeric(12,2),
    unmatched_copies  integer not null,
    loaded_at         timestamptz not null default now()
);


-- Duplicates with today's prices
create or replace view duplicate_cards with (security_invoker = true) as
select
    c.tab, c.name, c.number, c.detail, h.variant, h.quantity, m.confidence,
    tc.name as tcgplayer_name, s.name as tcgplayer_set, s.generation, pr.name as printing,
    p.market_price, p.low_price,
    round(p.market_price * h.quantity, 2) as market_value,
    p.price_date, tc.url
from dupe_holdings h
join dupe_cards c              on c.card_key = h.card_key
left join dupe_matches m       on m.card_key = h.card_key and m.variant = h.variant
left join tcgplayer.cards tc   on tc.product_id = m.product_id
left join tcgplayer.sets s     on s.set_id = tc.set_id
left join tcgplayer.printings pr on pr.printing_id = m.printing_id
left join tcgplayer.prices p   on p.product_id = m.product_id
                              and p.printing_id = m.printing_id
                              and p.price_date = (select max(price_date)
                                                  from tcgplayer.import_runs
                                                  where status = 'succeeded');


-- Duplicates with no record of the card in the unique checklist: same checklist card
-- and variant, or the same TCGplayer product and printing (confident matches only).
-- A function, not a view, so nothing is stored; run it ad hoc:
--     select * from collection.duplicates_without_unique();
-- (Earlier versions had a view with this name; it's dropped here.)
drop view if exists duplicates_without_unique;

create or replace function duplicates_without_unique()
returns table (
    tab text, name text, number text, detail text, variant text, quantity integer,
    confidence text, tcgplayer_name text, tcgplayer_set text, generation smallint,
    printing text, url text
)
language sql stable security invoker as $$
select
    c.tab, c.name, c.number, c.detail, h.variant, h.quantity, m.confidence,
    tc.name, s.name, s.generation, pr.name, tc.url
from collection.dupe_holdings h
join collection.dupe_cards c              on c.card_key = h.card_key
left join collection.dupe_matches m       on m.card_key = h.card_key and m.variant = h.variant
left join tcgplayer.cards tc              on tc.product_id = m.product_id
left join tcgplayer.sets s                on s.set_id = tc.set_id
left join tcgplayer.printings pr          on pr.printing_id = m.printing_id
where not exists (
    select 1
    from collection.holdings uh
    left join collection.card_matches um on um.card_key = uh.card_key and um.variant = uh.variant
    where (uh.card_key = h.card_key and uh.variant = h.variant)
       or (m.product_id is not null
           and m.confidence in ('manual', 'high', 'medium')
           and um.product_id = m.product_id
           and um.printing_id is not distinct from m.printing_id)
)
$$;

alter table dupe_cards            enable row level security;
alter table dupe_matches          enable row level security;
alter table dupe_holdings         enable row level security;
alter table dupe_holdings_history enable row level security;
alter table dupe_valuations       enable row level security;


-- ---------------------------------------------------------------------
-- Sealed products I own: a quantity per TCGplayer product. No matching step is needed,
-- the TCGplayer product id is the key. Needs sealed_schema.sql (tcgplayer schema) first.
-- Edit quantities directly, e.g.
--     update collection.sealed_holdings set quantity = 3, updated_at = now() where product_id = 668497;
-- ---------------------------------------------------------------------
create table if not exists sealed_holdings (
    product_id  bigint  primary key references tcgplayer.sealed_products,
    quantity    integer not null check (quantity >= 0),
    updated_at  timestamptz not null default now()
);

-- What I own, valued at the latest day's market price
create or replace view owned_sealed with (security_invoker = true) as
select
    h.product_id, p.set_name, p.name, h.quantity,
    p.market_price, p.low_price,
    round(p.market_price * h.quantity, 2) as market_value,
    p.price_date, p.url
from sealed_holdings h
left join tcgplayer.current_sealed_prices p on p.product_id = h.product_id
where h.quantity > 0;

alter table sealed_holdings enable row level security;
