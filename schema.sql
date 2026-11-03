-- =====================================================================
-- TCGplayer Pokémon price database – raw / staging layer
-- PostgreSQL 15+ (Supabase). Run once in the Supabase SQL Editor.
--
-- Everything lives in its own "tcgplayer" schema and stays close to
-- TCGplayer's API, so it can be reshaped later into an app-specific
-- design (in "public" or another schema) without losing anything.
-- =====================================================================

create schema if not exists tcgplayer;
set search_path to tcgplayer, public;


-- ---------------------------------------------------------------------
-- generations: one row per generation (lookup table)
-- ---------------------------------------------------------------------
create table generations (
    generation  smallint primary key,
    region      text not null,              -- 'Kanto', 'Johto', …
    series      text not null               -- 'Wizards of the Coast', 'EX', …
);

insert into generations (generation, region, series) values
    (1,  'Kanto',  'Wizards of the Coast'),
    (2,  'Johto',  'Wizards of the Coast / e-Card'),
    (3,  'Hoenn',  'EX'),
    (4,  'Sinnoh', 'Diamond & Pearl / Platinum / HeartGold SoulSilver'),
    (5,  'Unova',  'Black & White'),
    (6,  'Kalos',  'XY'),
    (7,  'Alola',  'Sun & Moon'),
    (8,  'Galar',  'Sword & Shield'),
    (9,  'Paldea', 'Scarlet & Violet'),
    (10, 'Kalos',  'Mega Evolution'),        -- treated as Gen 10 for now
    (0,  'Mixed', 'Sets spanning many generations (e.g. Jumbo Cards) or with no usable release date');


-- ---------------------------------------------------------------------
-- sets: one row per TCGplayer set ("group")
-- ---------------------------------------------------------------------
create table sets (
    set_id          integer  primary key,   -- TCGplayer groupId
    name            text     not null,      -- TCGplayer name, e.g. 'SWSH09: Brilliant Stars'
    abbreviation    text,                   -- TCGplayer abbreviation, e.g. 'BRS'
    generation      smallint not null references generations,
    release_date    date,                   -- TCGplayer publishedOn
    sort_order      integer  not null,      -- release order across all sets
    is_supplemental boolean  not null default false,  -- TCGplayer isSupplemental
    modified_on     timestamptz,            -- TCGplayer modifiedOn
    updated_at      timestamptz not null default now()
);

create index sets_generation_idx on sets (generation, sort_order);


-- ---------------------------------------------------------------------
-- cards: one row per TCGplayer product (a card in a set)
-- number and rarity are copied out of TCGplayer's extendedData for
-- convenience; extended_data keeps the full array exactly as returned
-- (HP, stage, card type, attacks, weakness…).
-- ---------------------------------------------------------------------
create table cards (
    product_id      bigint  primary key,    -- TCGplayer productId
    set_id          integer not null references sets,   -- TCGplayer groupId
    name            text    not null,
    clean_name      text,                   -- TCGplayer cleanName (no punctuation; good for search)
    number          text,                   -- extendedData 'Number': '4/102', 'TG05/TG30', 'SWSH001'
    rarity          text,                   -- extendedData 'Rarity'
    image_url       text,                   -- TCGplayer imageUrl
    url             text,                   -- TCGplayer product page
    is_presale      boolean not null default false,     -- TCGplayer presaleInfo.isPresale
    presale_release_date date,              -- TCGplayer presaleInfo.releasedOn
    extended_data   jsonb,                  -- TCGplayer extendedData, unchanged
    modified_on     timestamptz,            -- TCGplayer modifiedOn
    updated_at      timestamptz not null default now()
);

create index cards_set_idx  on cards (set_id);
create index cards_name_idx on cards (lower(name));


-- ---------------------------------------------------------------------
-- printings: TCGplayer's printing list for Pokémon
-- ('Normal', 'Holofoil', 'Reverse Holofoil', '1st Edition Holofoil', …),
-- loaded from catalog/categories/3/printings with TCGplayer's own ids.
-- Price rows store this 2-byte id instead of the text. If prices ever use
-- a printing name missing from TCGplayer's list, the loader adds it with
-- a negative id so nothing is lost.
-- ---------------------------------------------------------------------
create table printings (
    printing_id    smallint primary key,    -- TCGplayer printingId
    name           text not null unique,    -- matches subTypeName in pricing results
    display_order  smallint,                -- TCGplayer displayOrder
    modified_on    timestamptz              -- TCGplayer modifiedOn
);


-- ---------------------------------------------------------------------
-- prices: one row per card × printing × day (the price history)
-- Columns match TCGplayer's pricing/group results; subTypeName is
-- stored as printing_id.
-- ---------------------------------------------------------------------
create table prices (
    product_id        bigint   not null references cards,
    printing_id       smallint not null references printings,
    price_date        date     not null,
    market_price      numeric(10,2),
    low_price         numeric(10,2),
    mid_price         numeric(10,2),
    high_price        numeric(10,2),
    direct_low_price  numeric(10,2),
    primary key (product_id, printing_id, price_date)   -- fast price history per card
);

-- Rows arrive in date order, so a tiny BRIN index makes "all prices on date X" fast
create index prices_date_brin on prices using brin (price_date);


-- ---------------------------------------------------------------------
-- import_runs: one row per daily load (monitoring + "prices as of" date)
-- ---------------------------------------------------------------------
create table import_runs (
    run_id       bigint generated always as identity primary key,
    price_date   date not null,
    started_at   timestamptz not null default now(),
    finished_at  timestamptz,
    status       text not null default 'running'
                 check (status in ('running', 'succeeded', 'failed')),
    sets_loaded  integer,
    cards_loaded integer,
    price_rows   integer,
    message      text
);


-- ---------------------------------------------------------------------
-- current_prices: latest successful day's prices with everything an app
-- needs in one place, including the derived edition.
-- ---------------------------------------------------------------------
create view current_prices with (security_invoker = true) as
select
    s.generation,
    s.set_id,
    s.name          as set_name,
    s.sort_order    as set_sort_order,
    c.product_id,
    c.name,
    c.number,
    c.rarity,
    pr.name         as printing,
    case
        when pr.name ilike '1st edition%'  then '1st Edition'
        when s.name  ilike '%shadowless%'  then 'Shadowless'
        when s.generation <= 2             then 'Unlimited'
    end             as edition,
    p.market_price,
    p.low_price,
    p.mid_price,
    p.high_price,
    p.direct_low_price,
    p.price_date,
    c.image_url,
    c.url
from prices p
join cards     c  on c.product_id   = p.product_id
join sets      s  on s.set_id       = c.set_id
join printings pr on pr.printing_id = p.printing_id
where p.price_date = (
    select max(price_date) from import_runs where status = 'succeeded'
);


-- ---------------------------------------------------------------------
-- Security (Supabase): the "tcgplayer" schema isn't exposed through
-- Supabase's API, and row level security with no policies keeps it
-- locked even if it is exposed later. The daily loader connects with the
-- database password, which isn't affected by these rules.
-- ---------------------------------------------------------------------
alter table generations enable row level security;
alter table sets        enable row level security;
alter table cards       enable row level security;
alter table printings   enable row level security;
alter table prices      enable row level security;
alter table import_runs enable row level security;
