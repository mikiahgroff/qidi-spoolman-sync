from __future__ import annotations

from typing import Any

import httpx

TIMEOUT_SECONDS = 10.0
# Every SAVE_VARIABLE rewrites saved_variables.cfg; a dozen of them can take a while.
GCODE_TIMEOUT_SECONDS = 45.0


class MoonrakerError(Exception):
    pass


def tool_macro(n: int) -> str:
    return f"gcode_macro T{n}"


class MoonrakerClient:
    def __init__(self, base_url: str, api_key: str = "", client: httpx.Client | None = None):
        self._base_url = base_url.rstrip("/")
        headers = {"X-Api-Key": api_key} if api_key else {}
        self._client = client or httpx.Client(timeout=TIMEOUT_SECONDS, headers=headers)

    def _query(self, objects: dict[str, str]) -> dict[str, Any]:
        try:
            response = self._client.get(f"{self._base_url}/printer/objects/query", params=objects)
            response.raise_for_status()
            return response.json()["result"]["status"]
        except (httpx.HTTPError, ValueError, KeyError) as e:
            raise MoonrakerError(f"Failed to query printer state: {e}") from e

    def get_printer_state(self, tool_count: int) -> dict[str, Any]:
        """save_variables, print_stats, box_extras and the T0..T{n-1} macro variables."""
        objects = {"save_variables": "", "print_stats": "", "box_extras": ""}
        for n in range(tool_count):
            objects[tool_macro(n)] = ""
        return self._query(objects)

    def get_save_variables(self) -> dict[str, Any]:
        return self._query({"save_variables": ""}).get("save_variables", {}).get("variables", {})

    def get_loaded_slot(self) -> str | None:
        status = self._query({"box_extras": "loaded_slot"})
        return (status.get("box_extras") or {}).get("loaded_slot")

    def run_gcode_script(self, script: str) -> None:
        try:
            response = self._client.post(
                f"{self._base_url}/printer/gcode/script",
                json={"script": script},
                timeout=GCODE_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            raise MoonrakerError(f"Printer rejected gcode script: {e.response.text[:300]}") from e
        except httpx.HTTPError as e:
            raise MoonrakerError(f"Failed to send gcode script: {e}") from e

    def get_active_spool(self) -> int | None:
        try:
            response = self._client.get(f"{self._base_url}/server/spoolman/spool_id")
            response.raise_for_status()
            return response.json()["result"].get("spool_id")
        except (httpx.HTTPError, ValueError, KeyError) as e:
            raise MoonrakerError(f"Failed to read active spool: {e}") from e

    def set_active_spool(self, spool_id: int | None) -> None:
        """Set (or, with None, clear) Moonraker's active Spoolman spool."""
        body = {"spool_id": spool_id} if spool_id is not None else {}
        try:
            response = self._client.post(f"{self._base_url}/server/spoolman/spool_id", json=body)
            response.raise_for_status()
        except httpx.HTTPError as e:
            raise MoonrakerError(f"Failed to set active spool: {e}") from e

    def close(self) -> None:
        self._client.close()
