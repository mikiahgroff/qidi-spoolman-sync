from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

DEFAULT_SLOT_LOCATIONS = [
    "QIDI Box Slot 1",
    "QIDI Box Slot 2",
    "QIDI Box Slot 3",
    "QIDI Box Slot 4",
]

# Applied only when the firmware table has no entry for the material as written.
DEFAULT_MATERIAL_ALIASES = {
    "PLA PLUS": "PLA+",
    "PETG+": "PETG",
}

# The firmware's slot number for the external spool holder (`last_load_slot = 'slot16'`).
EXTERNAL_SLOT = 16


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    spoolman_url: str
    moonraker_url: str
    moonraker_api_key: str = ""
    slot_locations: list[str] = field(default_factory=lambda: list(DEFAULT_SLOT_LOCATIONS))
    external_location: str = ""
    poll_interval: int = 30
    active_spool_tracking: bool = True
    active_spool_poll_interval: float = 3.0
    tool_macro_variables: bool = True
    defer_while_printing: bool = True
    material_aliases: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_MATERIAL_ALIASES))
    filament_db_file: str = ""
    state_file: str = "/data/state.json"
    dry_run: bool = False
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env: dict | None = None) -> "Config":
        env = os.environ if env is None else env

        spoolman_url = env.get("SPOOLMAN_URL")
        moonraker_url = env.get("MOONRAKER_URL")
        if not spoolman_url:
            raise ConfigError("SPOOLMAN_URL is required")
        if not moonraker_url:
            raise ConfigError("MOONRAKER_URL is required")

        slot_locations_raw = env.get("SLOT_LOCATIONS")
        slot_locations = (
            [s.strip() for s in slot_locations_raw.split(",")]
            if slot_locations_raw
            else list(DEFAULT_SLOT_LOCATIONS)
        )

        material_aliases_raw = env.get("MATERIAL_ALIASES")
        if material_aliases_raw:
            try:
                material_aliases = json.loads(material_aliases_raw)
            except json.JSONDecodeError as e:
                raise ConfigError(f"MATERIAL_ALIASES is not valid JSON: {e}") from e
        else:
            material_aliases = dict(DEFAULT_MATERIAL_ALIASES)

        try:
            return cls(
                spoolman_url=spoolman_url.rstrip("/"),
                moonraker_url=moonraker_url.rstrip("/"),
                moonraker_api_key=env.get("MOONRAKER_API_KEY", ""),
                slot_locations=slot_locations,
                external_location=env.get("EXTERNAL_LOCATION", "").strip(),
                poll_interval=int(env.get("POLL_INTERVAL", 30)),
                active_spool_tracking=_parse_bool(env.get("ACTIVE_SPOOL_TRACKING", "true")),
                active_spool_poll_interval=float(env.get("ACTIVE_SPOOL_POLL_INTERVAL", 3)),
                tool_macro_variables=_parse_bool(env.get("TOOL_MACRO_VARIABLES", "true")),
                defer_while_printing=_parse_bool(env.get("DEFER_WHILE_PRINTING", "true")),
                material_aliases=material_aliases,
                filament_db_file=env.get("FILAMENT_DB_FILE", ""),
                state_file=env.get("STATE_FILE", "/data/state.json"),
                dry_run=_parse_bool(env.get("DRY_RUN", "false")),
                log_level=env.get("LOG_LEVEL", "INFO"),
            )
        except ValueError as e:
            raise ConfigError(f"Invalid number in configuration: {e}") from e

    def location_for_slot(self, slot: int) -> str | None:
        if 0 <= slot < len(self.slot_locations):
            return self.slot_locations[slot]
        if slot == EXTERNAL_SLOT and self.external_location:
            return self.external_location
        return None


def _parse_bool(value: str) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes", "on")
