# qidi-spoolman-sync: Specification (v0.2, new QIDI firmware)

A small service that keeps a QIDI Q2 printer's QIDI Box in sync with Spoolman.
The user sets a spool's **location** in Spoolman to e.g. `QIDI Box Slot 1`. The service then:

- tells the printer what filament is in that slot (touchscreen, QIDI Studio),
- sets Moonraker's active Spoolman spool whenever the Box switches slots (usage tracking),
- optionally keeps Fluidd's T0–T3 tool buttons showing each slot.

Language: **Python 3.12**, dependency `httpx`. Deployment: **Docker / docker-compose**.

---

## 1. Environment

| Component | Details |
|---|---|
| Printer | QIDI Q2 + one QIDI Box (4 slots), stock QIDI firmware (Dec 2026), Klipper + Moonraker |
| Printer host | `linaro-alip`; config dir `/home/mks/printer_data/config`; Klipper at `/home/qidi/klipper` |
| Moonraker | `http://<printer>:7125` (also proxied on 80). `[spoolman]` configured. |
| Spoolman | REST API under `/api/v1` |
| Web UI | Fluidd v1.30.5, QIDI build |

### 1.1 What the firmware update changed

- `printer.cfg` was replaced: the user's `[include spoolman.cfg]` and its macros
  (`SET_SLOT_SPOOL`, `USE_SLOT`, …) are gone. This version needs **no printer macros**.
- `filament_slotN` is now a **filament code** string (`'QFG90'`), not an index into
  `officiall_filas_list.cfg`. That file is still present but stale (Aug 2026).
- `color_slotN` is now a **list of hex strings** (`['060606']`), not a `[colordict]` key.
- `vendor_slotN` is still an int: `0` Generic, `1` QIDI.
- New status object `box_extras` (Moonraker-queryable): `loaded_slot` (`'slot0'`…,
  `'slot16'` = external holder), `is_tool_change`, and per-slot `filament_info`
  (`filament_id`, `filament_str`, `color_rgb_str`, …). The firmware computes
  `filament_info` from the save variables. Unrecognized values fall back to
  `QFA00` / PLA Basic / `#FAFAFA`.
- QIDI's Fluidd Box panel still reads the **old** integer format, so it can't show the new
  values. Fluidd's generic tool buttons (`gcode_macro T<n>` with `variable_color`,
  `variable_active`, `variable_spool_id`) still work.
- The touchscreen sets a slot with `SAVE_VARIABLE` on `filament_slotN`/`color_slotN`/
  `vendor_slotN`, followed by `UPDATE_FILAMENT_INFORMATION SLOT=… COLOR='…' VENDOR='…'
  FILAMENT='…'`. Its parameter formats are undocumented, so this service uses only
  `SAVE_VARIABLE`, which the firmware reads live.
- Klipper parses extended parameters with `shlex.split`, then `SAVE_VARIABLE`
  `ast.literal_eval`s `VALUE`. A string must be sent as `VALUE="'QFG90'"` and a list as
  `VALUE="['060606']"`. An **unknown command is not an error** (only a console message),
  so a 200 from `/printer/gcode/script` does not prove anything was applied.

### 1.2 Filament code table

The printer's `~/QIDI_Client/resource/filament_config/filament-0.4.json` maps names to codes.
Moonraker does not serve that path, so the id/name/type/vendor fields ship as
`filament_db.json` (56 entries; override with `FILAMENT_DB_FILE`). Code families:
`QFA*` PLA, `QFB*` ABS/ASA, `QFC*` PC, `QFG*` PETG, `QFU*` TPU, `QFN*` PA, …;
`QFx9x` = Generic (e.g. `QFA90` Generic PLA, `QFA91` Generic PLA+, `QFG90` Generic PETG).

### 1.3 Save variables

Per slot `N` (0-based; 0–15 for up to 4 Boxes; 16 = external holder):

| Variable | Owner | Meaning |
|---|---|---|
| `spool_slotN` | **ours** | Spoolman spool ID in that slot, `0` = none |
| `filament_slotN` | QIDI, written by us | Filament code, e.g. `'QFG90'` |
| `color_slotN` | QIDI, written by us | List of `RRGGBB` strings |
| `vendor_slotN` | QIDI, written by us | `0` Generic, `1` QIDI |
| `slotN` | QIDI | 1 = filament present. **Never write.** |
| `value_tN` | QIDI | Tool → slot (`'slotK'`). **Never write.** |

---

## 2. Behavior

### 2.1 Slot ↔ location mapping

`SLOT_LOCATIONS` is an ordered list; list index = Box slot. `EXTERNAL_LOCATION`, if set,
maps to slot 16. Locations match exactly (trimmed). Archived spools are ignored.
0 spools → none; 1 → that spool; 2+ → **conflict**: warn, no writes for that slot, and no
active-spool change for it.

### 2.2 Slot sync (every `POLL_INTERVAL`, default 30 s)

1. `GET /api/v1/spool`. On failure **skip the cycle**: never treat a failed fetch as "empty".
2. `GET /printer/objects/query?save_variables&print_stats&box_extras&gcode_macro T0…T3`.
   On failure, skip.
3. **Spool mapping** (always reconciled): if `spool_slotN` ≠ desired ID →
   `SAVE_VARIABLE VARIABLE=spool_slotN VALUE="<id>"`.
4. **Filament info**: §2.3.
5. **Tool buttons**: §2.5.
6. Send everything as one `POST /printer/gcode/script`, then **re-read save_variables and
   check every written value**. Save state only if all match. Otherwise log each mismatch
   and retry next cycle.

### 2.3 Filament info: edge-triggered, with repair

State file (`{"version": 2, "slots": {"N": {spool_id, filament_id, colors}}}`) records what
was last written. A file without `"version": 2` (from 0.1.x) is ignored.

Write `filament_slotN`, `vendor_slotN` and (if Spoolman has a color) `color_slotN` when:

- **Repair:** the printer's `filament_slotN` is not a valid code, or `color_slotN` is not a
  hex list (e.g. the integers 0.1.x wrote). This applies regardless of the state file.
- the desired `(spool_id, filament_id, colors)` differs from the stored tuple (a different
  spool was placed, or the spool's filament was edited in Spoolman).

Don't compare against the printer otherwise: the Box's RFID reader may legitimately set a
more specific QIDI code. **First run** (no stored tuple) with valid printer values and an
unchanged mapping: record a baseline, write nothing. **Empty slot:** only `spool_slotN = 0`.
**Printing/paused:** defer filament info until idle (`DEFER_WHILE_PRINTING`); the mapping
and tool buttons are still written.

### 2.4 Filament mapping

Only Generic and QIDI entries are used, because theirs are the only `vendor_slotN` values known.

1. Spoolman vendor starts with "QIDI": the QIDI entry of that type whose name best matches
   the Spoolman filament name ("Rapido Gray" → `QFA02` QIDI PLA Rapido). Ties go to "Basic",
   then the lowest code.
2. Otherwise the Generic entry for the material. Match the name with the vendor removed
   first ("PLA+" → `QFA91` Generic PLA+, "TPU-95A" → `QFU91` Generic TPU 95A, with hyphens
   and spaces treated as equal), then the type (PETG → `QFG90`).
3. Otherwise the QIDI entry of that type, preferring "Basic" (ASA → `QFB01`).
4. The raw material is tried first, then `MATERIAL_ALIASES`. No match: warn, skip filament
   info, still write the mapping.

Color: Spoolman `color_hex`, or every entry of `multi_color_hexes`, upper-cased without
`#`, alpha dropped → `['RRGGBB', …]`. No color: leave `color_slotN` alone.

### 2.5 Fluidd tool buttons (optional)

Applies only if `gcode_macro T0..T3` expose `color`, `spool_id` and `active`, i.e. the user
installed `printer/qidi_spoolman_sync.cfg`. Otherwise log one hint and skip. For tool `n`,
slot `K` comes from `value_tn`. Then:

- `color`: the desired color of `K`, or else the printer's `color_slotK[0]` if loaded, or else `""`
- `spool_id`: Spoolman spool in `K`, or `None`
- `active`: `loaded_slot == 'slotK'`

Send `SET_GCODE_VARIABLE` only for values that differ. These reset on a Klipper restart and
are re-sent on the next cycle.

### 2.6 Active spool (every `ACTIVE_SPOOL_POLL_INTERVAL`, default 3 s)

Query `box_extras.loaded_slot`:

| Loaded | Action |
|---|---|
| a managed slot with a spool | set active spool → that spool (`POST /server/spoolman/spool_id`) |
| a managed slot with no spool in Spoolman | clear the active spool (don't charge the old one) |
| a slot with no configured location (e.g. `slot16` without `EXTERNAL_LOCATION`), nothing, a conflict | leave it alone |

Act only when `(loaded_slot, decision)` changes, so a spool picked by hand in Fluidd stays
until the next slot change. Skip the request if Moonraker already has that spool.

### 2.7 Logging

One line per decision, e.g.
`slot 0: spool 12 | QFG90 (Generic PETG; generic PETG), vendor 0, color 000000 [spool changed]`.
Warnings are logged when they first appear and when they resolve, not every cycle.
Network errors: log, retry next cycle, state unchanged. A bad spool or slot never stops the
loop. SIGTERM shuts down cleanly. `DRY_RUN` logs every command and active-spool change and
sends nothing (no state writes either).

---

## 3. Out of scope

Writing NFC tags; changing QIDI's macros' behavior or `value_tN`; pushing data back into
Spoolman; more than one printer.
