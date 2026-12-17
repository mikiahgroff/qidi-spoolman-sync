"""Pure decision logic: (spools, printer state, stored state, config) -> commands.

Nothing in this module does I/O, so every rule here is unit-tested directly.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .config import EXTERNAL_SLOT, Config
from .filaments import (
    Filament,
    color_list,
    is_color_list,
    is_filament_code,
    pick_filament,
)
from .spoolman import Spool

PRINTING_STATES = {"printing", "paused"}
STATE_VERSION = 2

_SLOT_RE = re.compile(r"^slot(\d+)$")


@dataclass
class SyncResult:
    commands: list[str] = field(default_factory=list)
    # save_variables the printer must report after the commands run (verification).
    expected: dict[str, Any] = field(default_factory=dict)
    new_state: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    info: list[str] = field(default_factory=list)
    tool_macros_missing: bool = False


@dataclass(frozen=True)
class SlotMapping:
    """Which Spoolman spool is in each managed slot, from spool locations."""

    spools: dict[int, Spool | None]
    conflicts: frozenset[int]


def parse_slot(value: object) -> int | None:
    """'slot3' -> 3; anything else (None, '', 'slot-1') -> None."""
    if isinstance(value, str):
        m = _SLOT_RE.match(value.strip())
        if m:
            return int(m.group(1))
    return None


def managed_slots(config: Config) -> list[int]:
    slots = list(range(len(config.slot_locations)))
    if config.external_location:
        slots.append(EXTERNAL_SLOT)
    return slots


def resolve_slots(spools: list[Spool], config: Config) -> tuple[SlotMapping, list[str]]:
    by_location: dict[str, list[Spool]] = {}
    for spool in spools:
        if spool.location:
            by_location.setdefault(spool.location, []).append(spool)

    resolved: dict[int, Spool | None] = {}
    conflicts: set[int] = set()
    warnings: list[str] = []
    for slot in managed_slots(config):
        location = (config.location_for_slot(slot) or "").strip()
        matches = by_location.get(location, [])
        if len(matches) > 1:
            conflicts.add(slot)
            resolved[slot] = None
            ids = ", ".join(str(s.id) for s in matches)
            warnings.append(f"slot {slot}: location conflict, multiple spools ({ids}) in '{location}'")
        else:
            resolved[slot] = matches[0] if matches else None
    return SlotMapping(resolved, frozenset(conflicts)), warnings


def literal(value: Any) -> str:
    """Quote a value for SAVE_VARIABLE / SET_GCODE_VARIABLE.

    Klipper shlex-splits the parameters and then ast.literal_eval()s VALUE, so a string
    must reach it as "'QFG90'" and a list as "['060606']".
    """
    text = repr(value)
    if '"' in text:
        raise ValueError(f"refusing to send a value containing a double quote: {text}")
    return f'"{text}"'


def save_variable(name: str, value: Any) -> str:
    return f"SAVE_VARIABLE VARIABLE={name} VALUE={literal(value)}"


def _stored_slots(state: dict[str, Any]) -> dict[str, Any]:
    # State written by the pre-2026-12 version recorded old-format values; ignore it.
    if state.get("version") != STATE_VERSION:
        return {}
    return dict(state.get("slots", {}))


def run_sync_cycle(
    spools: list[Spool],
    printer_state: dict[str, Any],
    state: dict[str, Any],
    filament_db: dict[str, Filament],
    config: Config,
) -> SyncResult:
    stored_slots = _stored_slots(state)
    result = SyncResult(new_state={"version": STATE_VERSION, "slots": stored_slots})

    variables = (printer_state.get("save_variables") or {}).get("variables", {}) or {}
    print_status = (printer_state.get("print_stats") or {}).get("state", "")
    is_printing = print_status in PRINTING_STATES

    mapping, conflict_warnings = resolve_slots(spools, config)
    result.warnings.extend(conflict_warnings)

    desired_colors: dict[int, list[str]] = {}

    for slot in managed_slots(config):
        key = str(slot)
        if slot in mapping.conflicts:
            continue

        spool = mapping.spools.get(slot)
        desired_id = spool.id if spool else 0
        printer_id = _int(variables.get(f"spool_slot{slot}"))
        mapping_changed = printer_id != desired_id

        if spool is not None and variables.get(f"slot{slot}") == 0:
            result.warnings.append(
                f"slot {slot}: Spoolman expects spool {spool.id} here but nothing is loaded"
            )

        if mapping_changed:
            result.commands.append(save_variable(f"spool_slot{slot}", desired_id))
            result.expected[f"spool_slot{slot}"] = desired_id

        if spool is None:
            if mapping_changed:
                result.info.append(f"slot {slot}: spool {printer_id} -> none")
            stored_slots[key] = {"spool_id": 0, "filament_id": None, "colors": []}
            continue

        choice = pick_filament(
            filament_db, spool.material, spool.vendor, spool.filament_name, config.material_aliases
        )
        colors = color_list(spool.color_hexes)
        desired_colors[slot] = colors
        desired = {
            "spool_id": spool.id,
            "filament_id": choice.filament.id if choice else None,
            "colors": colors,
        }

        printer_filament = variables.get(f"filament_slot{slot}")
        printer_color = variables.get(f"color_slot{slot}")
        printer_valid = is_filament_code(printer_filament) and (
            not colors or is_color_list(printer_color)
        )
        stored = stored_slots.get(key)

        if not printer_valid:
            # Covers values written by the old (integer-index) version of this service.
            reason = (
                f"repair: printer has filament_slot{slot}={printer_filament!r}, "
                f"color_slot{slot}={printer_color!r}"
            )
        elif stored is None and not mapping_changed:
            # First run: trust the printer's (valid) filament info for an unchanged spool.
            stored_slots[key] = desired
            continue
        elif stored == desired:
            continue
        else:
            same_spool = stored is not None and stored.get("spool_id") == spool.id
            reason = "filament edited in Spoolman" if same_spool else "spool changed"

        if is_printing and config.defer_while_printing:
            result.info.append(f"slot {slot}: filament info deferred while {print_status} ({reason})")
            continue

        if choice is None:
            result.warnings.append(
                f"slot {slot}: spool {spool.id} material {spool.material!r} has no entry in the "
                "firmware filament table; filament info not written"
            )
            continue

        fil = choice.filament
        result.commands.append(save_variable(f"filament_slot{slot}", fil.id))
        result.commands.append(save_variable(f"vendor_slot{slot}", fil.vendor_id))
        result.expected[f"filament_slot{slot}"] = fil.id
        result.expected[f"vendor_slot{slot}"] = fil.vendor_id
        color_text = "color unchanged (none in Spoolman)"
        if colors:
            result.commands.append(save_variable(f"color_slot{slot}", colors))
            result.expected[f"color_slot{slot}"] = colors
            color_text = "color " + ",".join(colors)
        result.info.append(
            f"slot {slot}: spool {spool.id} | {fil.id} ({fil.name}; {choice.reason}), "
            f"vendor {fil.vendor_id}, {color_text} [{reason}]"
        )
        stored_slots[key] = desired

    if config.tool_macro_variables:
        _tool_macro_commands(result, printer_state, variables, mapping, desired_colors, config)

    return result


def _tool_macro_commands(
    result: SyncResult,
    printer_state: dict[str, Any],
    variables: dict[str, Any],
    mapping: SlotMapping,
    desired_colors: dict[int, list[str]],
    config: Config,
) -> None:
    """Keep Fluidd's tool buttons (T0..Tn macro variables) showing each tool's slot.

    Fluidd draws `variables.color` as the button colour, highlights `variables.active`, and
    reads `variables.spool_id` in its spool picker. A tool maps to a Box slot through the
    firmware's `value_tN` variable, so each button shows what pressing it would load.
    """
    loaded = parse_slot((printer_state.get("box_extras") or {}).get("loaded_slot"))
    for n in range(len(config.slot_locations)):
        macro = printer_state.get(f"gcode_macro T{n}")
        if not isinstance(macro, dict) or not {"color", "spool_id", "active"} <= macro.keys():
            result.tool_macros_missing = True
            return

        slot = parse_slot(variables.get(f"value_t{n}"))
        if slot is None:
            slot = n
        spool = mapping.spools.get(slot)
        if slot in desired_colors and desired_colors[slot]:
            color = desired_colors[slot][0]
        elif is_color_list(variables.get(f"color_slot{slot}")) and variables.get(f"slot{slot}") != 0:
            color = variables[f"color_slot{slot}"][0].upper()
        else:
            color = ""
        want = {
            "color": color,
            "spool_id": spool.id if spool else None,
            "active": loaded is not None and loaded == slot,
        }
        for var, value in want.items():
            if macro.get(var) != value:
                result.commands.append(
                    f"SET_GCODE_VARIABLE MACRO=T{n} VARIABLE={var} VALUE={literal(value)}"
                )


@dataclass(frozen=True)
class ActiveSpoolDecision:
    action: str  # "set" | "clear" | "leave"
    spool_id: int | None = None
    reason: str = ""


def decide_active_spool(loaded_slot: object, mapping: SlotMapping, config: Config) -> ActiveSpoolDecision:
    slot = parse_slot(loaded_slot)
    if slot is None:
        return ActiveSpoolDecision("leave", reason=f"no slot loaded ({loaded_slot!r})")
    if config.location_for_slot(slot) is None:
        return ActiveSpoolDecision("leave", reason=f"slot {slot} has no Spoolman location configured")
    if slot in mapping.conflicts:
        return ActiveSpoolDecision("leave", reason=f"slot {slot} has a location conflict")
    spool = mapping.spools.get(slot)
    if spool is None:
        return ActiveSpoolDecision("clear", reason=f"slot {slot} is loaded but has no spool in Spoolman")
    return ActiveSpoolDecision("set", spool.id, reason=f"slot {slot} loaded")


def _int(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0
