from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import httpx

TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class Spool:
    id: int
    location: str | None
    material: str | None
    color_hexes: list[str] = field(default_factory=list)  # upper-case, no '#'
    vendor: str | None = None
    filament_name: str | None = None

    @property
    def color_hex(self) -> str | None:
        return self.color_hexes[0] if self.color_hexes else None

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> "Spool":
        filament = data.get("filament") or {}
        vendor = filament.get("vendor") or {}
        colors: list[str] = []
        if filament.get("color_hex"):
            colors = [filament["color_hex"]]
        elif filament.get("multi_color_hexes"):
            multi = filament["multi_color_hexes"]
            colors = multi.split(",") if isinstance(multi, str) else list(multi)
        colors = [c.strip().lstrip("#").upper() for c in colors if c and c.strip()]
        return cls(
            id=data["id"],
            location=(data.get("location") or "").strip() or None,
            material=filament.get("material"),
            color_hexes=colors,
            vendor=vendor.get("name"),
            filament_name=filament.get("name"),
        )


class SpoolmanError(Exception):
    pass


class SpoolmanClient:
    def __init__(self, base_url: str, client: httpx.Client | None = None):
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=TIMEOUT_SECONDS)

    def get_spools(self) -> list[Spool]:
        try:
            response = self._client.get(f"{self._base_url}/api/v1/spool")
            response.raise_for_status()
            items = response.json()
        except (httpx.HTTPError, ValueError) as e:
            raise SpoolmanError(f"Failed to fetch spools from Spoolman: {e}") from e

        return [Spool.from_api(item) for item in items if not item.get("archived")]

    def close(self) -> None:
        self._client.close()
