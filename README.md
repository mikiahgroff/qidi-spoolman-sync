# qidi-spoolman-sync

Keeps a QIDI Q2 printer's QIDI Box in sync with [Spoolman](https://github.com/Donkie/Spoolman).

Set a spool's **location** in Spoolman to e.g. `QIDI Box Slot 1`, and this service:

1. **Tells the printer what's in each slot.** It writes the slot's filament type and color
   in the firmware's own format, so the QIDI touchscreen and QIDI Studio show it.
2. **Tracks the active spool.** When the Box switches slots (`box_extras.loaded_slot`), it
   sets that slot's spool as Moonraker's active Spoolman spool. Filament usage is then
   charged to the spool actually feeding.
3. **Shows slots in Fluidd** (optional). It keeps Fluidd's T0–T3 tool buttons colored with
   each slot's filament and linked to its Spoolman spool.

See [`SPEC.MD`](./SPEC.MD) for the full behavior spec.

> **Firmware note (Dec 2026):** QIDI's current Q2 firmware changed the slot variables.
> `filament_slotN` is now a code such as `'QFG90'`, and `color_slotN` is a list such as
> `['060606']`. Before this, both were integer indexes into `officiall_filas_list.cfg`.
> Version 0.1.0 of this service wrote the old integers, which the new firmware can't read.
> 0.2.0 writes the new format and repairs any old-format values it finds.
> The firmware update also removes the `spoolman.cfg` macros 0.1.0 relied on. 0.2.0 no
> longer needs any printer macros.

## Requirements

- A QIDI Q2 with a QIDI Box, on the current stock firmware (Klipper + Moonraker).
- Spoolman connected to the printer in Moonraker (`[spoolman]` in `moonraker.conf`).
- Spool **locations** in Spoolman that match the slot names you configure (default
  `QIDI Box Slot 1`..`4`).

## Setup

1. Copy `.env.example` to `.env` and fill in your real `SPOOLMAN_URL` and `MOONRAKER_URL`.
   Also set `MOONRAKER_API_KEY` if your Moonraker requires one; otherwise this host's IP
   must be in Moonraker's `trusted_clients`. **`.env` is gitignored, so never commit it.**
2. **Run with `DRY_RUN=true` first.** It logs every command it would send and every active
   spool change it would make, and sends nothing. Check the logs before turning it off.
3. `docker compose up -d --build`, or use the prebuilt image (see below).
4. Once you're confident, set `DRY_RUN=false` and restart. After each write, the service
   reads the values back from the printer. Klipper answers OK even for unknown commands,
   so a "success" response alone proves nothing.

### Optional: slots in Fluidd

QIDI's Fluidd build has a Box panel, but it still reads the old integer format, so on the
new firmware it shows nothing useful. To show slots on Fluidd's tool buttons instead:

1. Copy [`printer/qidi_spoolman_sync.cfg`](./printer/qidi_spoolman_sync.cfg) to
   `~/printer_data/config/` on the printer.
2. Add `[include qidi_spoolman_sync.cfg]` at the **end** of `printer.cfg`.
3. Restart Klipper (`FIRMWARE_RESTART`) while the printer is idle.

This only adds variables to QIDI's T0–T3 macros. Their gcode is unchanged. Each button
shows the slot that tool would load (the firmware's `value_tN` mapping), and the loaded
slot's button is highlighted. A firmware update can remove the include line again. If that
happens, the service logs a warning and keeps syncing everything else.

### Using the prebuilt image

CI publishes a multi-arch (amd64/arm64) image to GitHub Container Registry on every push to
`main`, on version tags, and for pull requests from this repo (`:pr-N`, `:sha-<commit>`):

```bash
docker pull ghcr.io/mikiahgroff/qidi-spoolman-sync:latest
```

## Configuration

All configuration is via environment variables (see `.env.example`):

| Variable | Default | Notes |
|---|---|---|
| `SPOOLMAN_URL` | (required) | e.g. `http://spoolman:7912` |
| `MOONRAKER_URL` | (required) | e.g. `http://192.168.1.50:7125` |
| `MOONRAKER_API_KEY` | empty | Sent as `X-Api-Key` if set |
| `SLOT_LOCATIONS` | `QIDI Box Slot 1,…,QIDI Box Slot 4` | Comma-separated; list index = Box slot |
| `EXTERNAL_LOCATION` | empty | Spoolman location for the external spool holder (firmware `slot16`). Empty means it isn't managed, and the active spool is left alone while it's loaded. |
| `POLL_INTERVAL` | `30` | Seconds between slot syncs |
| `ACTIVE_SPOOL_TRACKING` | `true` | Follow `loaded_slot` and set Moonraker's active spool |
| `ACTIVE_SPOOL_POLL_INTERVAL` | `3` | Seconds between `loaded_slot` checks |
| `TOOL_MACRO_VARIABLES` | `true` | Update Fluidd tool-button variables when the include is installed |
| `DEFER_WHILE_PRINTING` | `true` | Don't change filament info mid-print |
| `MATERIAL_ALIASES` | `{"PLA PLUS": "PLA+", "PETG+": "PETG"}` | Used only when a material has no entry as written |
| `FILAMENT_DB_FILE` | bundled | Path to an alternative filament code table (JSON) |
| `STATE_FILE` | `/data/state.json` | Mount a volume at `/data` |
| `DRY_RUN` | `false` | Log what it would do; send nothing |
| `LOG_LEVEL` | `INFO` | |

## Development

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest
```

`tests/fixtures/saved_variables.cfg` is a real capture from a Q2 on the new firmware.
`src/qidi_spoolman_sync/filament_db.json` holds the id/name/type/vendor fields of the
printer's `~/QIDI_Client/resource/filament_config/filament-0.4.json`.

## Out of scope

- Writing NFC tags, KlipperScreen, changing QIDI's macros' behavior, or `value_tN`.
- Pushing data back into Spoolman. Locations are the source of truth.
- More than one printer.

## License

MIT. See [`LICENSE`](./LICENSE).
