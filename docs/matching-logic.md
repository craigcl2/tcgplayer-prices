# Matching checklist cards to TCGplayer products

How `src/collection.py` turns a row in the checklist workbook (MasterEmerald's `PokemonTCG_v*.xlsm`) into a TCGplayer product and printing, so it can be priced. The same logic runs for the unique workbook and the duplicates workbook. Set-name lookup lives in `src/tcg_set_prices.py`.

Two data files steer it, both plain CSVs in the project root:

- `set_mapping.csv` – which TCGplayer set(s) each checklist tab corresponds to
- `match_overrides.csv` – per-card manual fixes

## 1. The two vocabularies

| | Checklist workbook | TCGplayer |
|---|---|---|
| Granularity | One row per card; one *column* per variant (Have, Rev Holo, 1st Edition, Shadowless, Poké Ball ...) | One *product* per card (sometimes several products for one card); one *price row per printing* |
| Set | One tab per set, plus a "Set Name" column | One "group" per set, with its own naming (`SWSH09: Brilliant Stars`, `XY - Flashfire`, `Base Set (Shadowless)`) |
| Number | Free-form cell: `004/102`, `TG05/TG30`, `SWSH001`, `50a`, a float, or blank | `Number` in the product's extended data, same kinds of formats |
| Name | `Tapu Lele-GX`, `Nidoran ♀`, `Flabébé`, tags like `[High Plains]` | `Tapu Lele GX`, `Nidoran F`, `Charizard (Secret) - 4/102 (Jumbo)` |
| Ownership | A quantity, `-` (variant doesn't exist), or a tick | Not applicable |

The matcher's job is to bridge these. The unit it matches is **card × variant** (one `Match` per owned-or-not variant cell), not just the card.

## 2. Reading the checklist (`read_checklist`)

- A sheet counts as a card list only if its header starts `Name`, `Set Name`, `Number`. Others are ignored, and so is the sheet `Card Search`.
- Column G (index 6) is the "detail" – its header varies by tab (`Rarity`, `Description` ...) and its value is used later as matching context.
- Variant columns run from column H up to the column headed `Home`.
- A row needs a name and at least a set name, number or ownership cell; empty rows are skipped.
- Each card gets a key `tab|name|number|detail`, with `#2`, `#3` ... appended for duplicate rows so every row stays distinct.
- **Quantity parsing** (`_quantity`): empty → 0; number → that number; `-` or `–` → `None` (variant doesn't exist, no match is attempted); `x`, `✓`, `✔`, `y`, `yes` → 1; digits in a string → that number; anything else (a note typed into the cell) → 0.

## 3. Normalising text

All comparisons use normalised forms so the two naming styles meet in the middle.

**Names** (`_ascii`, `_words`, `compact`, `base_name`)

- Symbols are spelled out: `♀` → ` F`, `♂` → ` M`, `☆`/`★` → ` Star`, `δ` → ` Delta Species`, curly apostrophe → `'`.
- Accents are stripped (NFKD), text is lower-cased, `&` becomes `and`, and everything that isn't `[a-z0-9]` is a word break.
- `compact()` joins the words with no separator and drops `and`, so `Tapu Lele-GX` and `Tapu Lele GX` both become `tapulelegx`.
- `base_name()` strips `(...)` and `[...]` tags and a trailing ` - 4/102`-style number from a TCGplayer name before comparing. The same is applied to the checklist name, so `Charizard [High Plains]` compares as `charizard`.
- `tag_words()` collects the words *inside* those brackets (`Charizard (Secret) - 4/102 (Jumbo)` → `{secret, jumbo}`; digits dropped). These are kept as evidence, see §6.

**Numbers** (`norm_number`) – produces `(prefix, integer, suffix)`:

| Input | Result |
|---|---|
| `004/102` | `('', 4, '')` |
| `TG05/TG30` | `('TG', 5, '')` |
| `SWSH001` | `('SWSH', 1, '')` |
| `50a` | `('', 50, 'A')` |

Everything after `/` is ignored, spaces and dashes are removed, leading zeros dropped. Floats like `4.0` from Excel are treated as `4`. An unparseable value becomes `('?', text, '')`; blank → `None` (no number evidence).

**Set names** (`name_key` in `tcg_set_prices.py`)

- Same accent/`&`/`and` handling, then a leading `EX` word is dropped when more words follow, so `EX Ruby & Sapphire` = `Ruby and Sapphire`.
- `lookup()` tries, in order: the full name, the name with a series prefix glued on (`bw`, `xy`, `sm`), a plural/singular variant of each, and finally the names with TCGplayer's set code removed (`SET_CODE` strips `ex`, `bw`, `xy`, `sm`, `swsh`, `sv`, `me` plus an optional number and a `:` or `-`, e.g. `SWSH09: `, `XY - `, `SV: `).

**Stop-words** – words that carry no identifying weight and are ignored when building name/context word sets: `a an and the of in on for to with from by at or is it its this that set sets card cards promo promos pokemon tcg holo holofoil non edition unlimited collection box pack packs deck decks series black star exclusive exclusives`.

## 4. Which TCGplayer sets to search (`set_mapping.csv`)

`load_mapping` turns each checklist tab into `(list of TCGplayer group ids, fallback allowed)`.

Columns: `checklist_tab`, `tcgplayer_sets` (`;`-separated), `fallback_to_card_set` (`yes`/`no`; default yes), `notes`.

- A tab maps to one or more TCGplayer sets. Names go through the loose set lookup above, so exact TCGplayer spelling isn't required. A name that can't be found prints a note and is skipped.
- A tab *not* in the file is looked up by its own name; if that fails it has no sets and its cards come out as `no candidates`.
- The file currently covers all 296 tabs. Patterns worth knowing:
  - **Many tabs → one set:** all Prize Pack series (`Play! Pokémon Prize Packs S1–S9`) map to `Prize Pack Series Cards`; each pair of trainer-kit halves (`XY Trainer Kit (Sylveon)` / `(Noivern)`) maps to the combined kit.
  - **One tab → many sets:** `McDonald's Collection` maps to each yearly McDonald's set; `Additional Cards` maps to a list of mixed promo sets.
  - **Best-guess buckets:** tabs with no dedicated TCGplayer set (Nintendo Sample, Futsal, Metal Cards, Player Reward Program ...) map to `Miscellaneous Cards & Products`; `Box Toppers` maps to `Jumbo Cards`.
  - **Matched through their own set:** `Pre-Release` has no mapped sets, so every card matches through the fallback below (the card's "Set Name" column).
  - **Deliberately unmatched:** `Error Cards`, `Uncorrected Error Cards`, `Unconfirmed Error Cards`, `Unconfirmed Cards` are `fallback_to_card_set = no` with no sets, because TCGplayer doesn't price errors separately. They show up as unmatched, not as mistakes.
- The checklist's generation for a tab is taken from its first mapped set; no set means generation 0.

### Fallback to the card's own set

If a card finds nothing in its mapped set(s) and fallback is allowed, the matcher looks in the set named by the card's own **Set Name** column (resolved first via `set_mapping.csv`, then by direct lookup; the mapped sets are excluded). A match found this way is always graded `approximate` (see §7) and noted "matched to the regular card from its set – price is only a guide". This is how reprints in promo tabs, e.g. a Prize Pack card, get a stand-in price.

## 5. Manual overrides (`match_overrides.csv`)

Columns: `checklist_tab`, `name`, `number`, `variant`, `tcgplayer_product_id`, `tcgplayer_printing`, `note`.

- Key is `(tab, name, number, variant)`. If no exact row exists, the same row with an **empty variant** is tried, so one line can cover all variants of a card.
- `tcgplayer_product_id` of `none`, `skip` or `0` means "this isn't on TCGplayer" – the card stays unmatched with that note and never appears as a guess.
- A real product id forces the match with confidence `manual` (which counts as fully trusted). If `tcgplayer_printing` is given and has a price it's used; if it has no price the printing is left empty with an explanatory note; if it's blank the normal printing rules (§8) choose.
- An id that isn't in the downloaded data is ignored with a note, and normal matching continues.
- Overrides win over everything else and are shared by the unique and duplicates workbooks.

The project convention is to tune the rules and `set_mapping.csv` first and use overrides only for true one-offs.

## 6. Finding and scoring the product

### Candidate pool (`_candidates`)

For each mapped set, candidates are the union of:

1. every product in that set with the same **card number** (ignoring prefix/suffix), and
2. products sharing one of the card's **two rarest name words** (words not in the stop-words, ranked by how few products in that set contain them).

### Variant filter (`_allowed`)

Applied before scoring, so the wrong kind of product never competes:

- **Pattern cards.** TCGplayer lists Poké Ball and Master Ball pattern cards as separate products with `Poke Ball Pattern` / `Master Ball Pattern` in the name. A checklist variant `Poké Ball` or `Master Ball` may only match a product of that pattern; any other variant may only match a product with *no* pattern. (The regex needs `ball` followed by `pattern`/`reverse`/`holo`, so the trainer card "Poké Ball" isn't mistaken for a pattern.)
- **Shadowless.** When the tab maps to a set whose name contains "Shadowless", the variants `Shadowless` and `1st Edition` may only match products from the shadowless set; every other variant may only match products from the non-shadowless sibling.

### Score (`_score`)

Each remaining candidate scores:

| Component | Rule | Points |
|---|---|---|
| Name similarity `sim` | `difflib` ratio on compacted base names; forced to ≥ 0.9 if one name contains the other (and the shorter is ≥ 4 characters); exactly 1.0 if equal | `50 × sim` |
| Number | exact `(prefix, int, suffix)` match | +40 |
| | same integer and suffix, different prefix (`SVP 001` vs `001`) | +20 |
| | same integer but one side has a suffix (`50a` vs `50`) | +20 |
| | either side has no number | 0 |
| | numbers differ | −40 |
| Product tags | tags are the bracketed words on the TCGplayer name, minus `holo`/`holofoil`. Overlap fraction with the card's context set (below) | `+20 × overlap − 12 × (1 − overlap)` |
| Set-name words | words in the product's name or set name that aren't in its base name, overlapping the card's context | `+5` each, max +15 |

**Card context** (`_card_context`) is the bag of non-stop-words drawn from the tab name, Set Name column, the detail column (rarity/description), tags in the card's own name (`[High Plains]`, `(Staff)`), the Stage and the card type. It is how `Charizard` with detail "Secret Rare" prefers the `(Secret)` product over the plain one.

### Choosing the winner (`_best`)

- Highest score wins.
- A result is rejected (no match) if the best score is below 45 **or** name similarity is below 0.5.
- `margin` = best score minus the runner-up (99 if only one candidate). A small margin means the choice was ambiguous.

## 7. Confidence levels

| Level | Rule | Counted in headline value |
|---|---|---|
| `manual` | An override supplied the product | Yes |
| `high` | exact number match, `sim ≥ 0.85`, margin ≥ 8 | Yes |
| `medium` | number matches at least loosely and `sim ≥ 0.7`; or no number evidence, `sim ≥ 0.95`, margin ≥ 8 | Yes |
| `low` | Anything else that cleared the minimum score – a "best guess" | No |
| `approximate` | Found through the card's own set fallback | No (shown separately as an approximate value) |
| `unmatched` | No candidate, or marked `none` in overrides | No |

`CONFIDENT = {manual, high, medium}` is what feeds "Collection value", the Top Cards sheet and the duplicate-vs-unique comparison.

**Needs Review sheet** lists everything that isn't `high` or `manual`, plus any matched product whose chosen printing has no price (issue shown as "no price"). Owned cards sort first.

## 8. Choosing the printing (`_pick_printing`)

TCGplayer prices each *printing* of a product separately (`Normal`, `Holofoil`, `Reverse Holofoil`, `1st Edition`, `1st Edition Holofoil`, `Unlimited`, `Unlimited Holofoil`). The checklist variant column picks which one.

First: if the product has no priced printing at all → no price, note "no TCGplayer price for this card". If it has exactly one printing, that one is used (except for `1st Edition`, `Rev Holo` and `Shadowless`, which must be confirmed against the table below).

Variant-specific preference lists, tried in order, first available wins:

| Checklist variant | Preferred TCGplayer printings |
|---|---|
| `1st Edition` | `1st Edition Holofoil`, `1st Edition`, `1st Edition Normal`, then any printing containing "1st edition" |
| `Shadowless` | `Unlimited Holofoil`, `Unlimited`, `Holofoil`, `Normal` |
| `Rev Holo` | `Reverse Holofoil` |
| `Poké Ball`, `Master Ball` | `Reverse Holofoil`, `Holofoil`, `Normal` |
| `Holo Variant` | `Holofoil`, `Reverse Holofoil` |
| `Additional` | none – gets a printing only through the single-printing shortcut above; otherwise "no printing" |

If none is available the printing is left empty with a note listing what TCGplayer does have.

**`Have` and `Unlimited`** (and any variant not in the table) use content hints from the card's detail and name:

1. "reverse" in the text and a `Reverse Holofoil` price exists → `Reverse Holofoil`.
2. "non-holo" in the text → `Normal`, else `Unlimited`, else `1st Edition`.
3. For `Unlimited` only: 1st Edition and Reverse printings are discarded first. If both `Holofoil` and `Normal` remain, the rarity decides – detail text containing `holo`, `rare`, `ex`, `gx`, `v`, `vmax`, `vstar`, `full art`, `secret` or `illustration` → `Holofoil`, otherwise `Normal`, with the note "both normal and holofoil exist – chosen by rarity".
4. Otherwise the default order is `Holofoil`, `Normal`, `Unlimited Holofoil`, `Unlimited`, `1st Edition Holofoil`, `1st Edition`, `Reverse Holofoil`. When more than one printing existed, the note records the options so the choice can be reviewed.

## 9. Duplicates versus unique collection

The duplicates workbook goes through the same pipeline, then `find_orphans` flags duplicates with no record of that card in the unique list. A card counts as "the same" if either:

- the same checklist card key and variant (`tab|name|number|detail`), **or**
- the same TCGplayer product id and printing – but only for matches in `CONFIDENT`, so guesses can't hide a missing card.

Duplicates with quantity > 0 and neither key present among the unique owned cards are reported (and in the database via `collection.duplicates_without_unique()`).

## 10. Known soft spots

- **Rarity heuristic** in §8 is a regex on free text – an `Unlimited` card whose detail says "Rare" but has both a Normal and Holofoil printing will pick Holofoil.
- **Number-less cards** can only reach `medium` with a near-exact name and a clear margin; otherwise they're `low`.
- **Fallback sets** give regular-card prices for promo or stamped versions, which can be far off; that's why `approximate` is excluded from totals.
- The scoring thresholds (45 / 0.5 / 0.85 / 0.7 / margin 8) were tuned against a simulated catalogue (99.9% correct) and need re-checking against real data – see open item 1 in `CLAUDE.md`.
- Printing names and the Poké Ball / Master Ball naming are assumptions to verify against real data (open item 2 in `CLAUDE.md`).
