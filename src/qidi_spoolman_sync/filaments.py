"""QIDI filament codes (the firmware's `filament_slotN` values) and mapping from Spoolman.

Since the late-2026 QIDI firmware, `filament_slotN` holds a filament code such as
``'QFG90'`` (Generic PETG) instead of an index into ``officiall_filas_list.cfg``, and
``color_slotN`` holds a list of hex strings such as ``['060606']`` instead of a key into
``[colordict]``. The code table lives on the printer at
``~/QIDI_Client/resource/filament_config/filament-0.4.json``, which Moonraker does not
serve, so a copy (id/name/type/vendor only) ships as ``filament_db.json``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from importlib import resources

GENERIC = "Generic"
QIDI = "QIDI"

# vendor_slotN values the firmware itself writes alongside these codes.
VENDOR_IDS = {GENERIC: 0, QIDI: 1}

_CODE_RE = re.compile(r"^QF[A-Z]\d{2}$")
_HEX_RE = re.compile(r"^[0-9A-F]{6}$")


@dataclass(frozen=True)
class Filament:
    id: str
    name: str
    type: str
    vendor: str

    @property
    def vendor_id(self) -> int:
        return VENDOR_IDS[self.vendor]


@dataclass(frozen=True)
class FilamentChoice:
    filament: Filament
    reason: str


def load_filament_db(path: str | None = None) -> dict[str, Filament]:
    """Load the code table: the bundled copy, or a JSON file in the same shape."""
    if path:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    else:
        raw = json.loads(
            resources.files("qidi_spoolman_sync").joinpath("filament_db.json").read_text("utf-8")
        )
    return {
        item["id"]: Filament(
            id=item["id"],
            name=item["name"],
            type=item["type"].strip().upper(),
            vendor=item["vendor"],
        )
        for item in raw
    }


def is_filament_code(value: object) -> bool:
    return isinstance(value, str) and bool(_CODE_RE.match(value))


def is_color_list(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) > 0
        and all(isinstance(v, str) and _HEX_RE.match(v.upper()) for v in value)
    )


def normalize_material(material: str | None, aliases: dict[str, str]) -> str:
    m = (material or "").strip().upper()
    upper_aliases = {k.strip().upper(): v.strip().upper() for k, v in aliases.items()}
    return upper_aliases.get(m, m)


def _is_qidi_vendor(vendor_name: str | None) -> bool:
    return bool(vendor_name) and vendor_name.strip().upper().startswith("QIDI")


def _words(text: str | None) -> set[str]:
    return {w for w in re.split(r"[^A-Z0-9+]+", (text or "").upper()) if w}


def pick_filament(
    db: dict[str, Filament],
    material: str | None,
    vendor_name: str | None,
    filament_name: str | None,
    aliases: dict[str, str],
) -> FilamentChoice | None:
    """Choose the firmware filament code for a Spoolman filament.

    Only Generic and QIDI entries are considered: those are the two vendors whose
    ``vendor_slotN`` value is known (0 and 1).

    1. QIDI-branded spool: the QIDI entry of that type whose name best matches the
       Spoolman filament name (e.g. "Rapido Gray" -> "QIDI PLA Rapido"), tie -> "Basic",
       then lowest code.
    2. Otherwise: the Generic entry whose type matches exactly (PLA -> QFA90,
       PLA+ -> QFA91, PETG -> QFG90, ...). The raw material is tried before aliases, so
       "PLA+" finds "Generic PLA+" rather than collapsing to PLA.
    3. Otherwise: the QIDI entry of that type, preferring "Basic", then lowest code.
    """
    raw = (material or "").strip().upper()
    if not raw:
        return None
    candidates_types = [raw]
    aliased = normalize_material(raw, aliases)
    if aliased != raw:
        candidates_types.append(aliased)

    usable = [f for f in db.values() if f.vendor in VENDOR_IDS]

    for mtype in candidates_types:
        # "Generic PLA+" has type PLA, so also match on the name with the vendor removed.
        by_name = [f for f in usable if _product(f) == mtype.replace("-", " ")]
        of_type = [f for f in usable if f.type == mtype and f not in by_name]
        if not by_name and not of_type:
            continue
        qidi = [f for f in by_name if f.vendor == QIDI] + sorted(
            (f for f in of_type if f.vendor == QIDI), key=lambda f: f.id
        )
        generic = [f for f in by_name if f.vendor == GENERIC] + sorted(
            (f for f in of_type if f.vendor == GENERIC), key=lambda f: f.id
        )

        if _is_qidi_vendor(vendor_name) and qidi:
            name_words = _words(filament_name)

            def score(f: Filament) -> tuple[int, int, str]:
                distinctive = _words(f.name) - {"QIDI", mtype} - _words(mtype)
                overlap = len(distinctive & name_words)
                return (-overlap, 0 if "BASIC" in distinctive else 1, f.id)

            best = min(qidi, key=score)
            return FilamentChoice(best, f"QIDI spool, type {mtype}")

        if generic:
            return FilamentChoice(generic[0], f"generic {mtype}")

        if qidi:
            best = min(qidi, key=lambda f: (0 if "BASIC" in f.name.upper() else 1, f.id))
            return FilamentChoice(best, f"no Generic {mtype} in firmware table, closest QIDI entry")

    return None


def color_list(color_hexes: list[str]) -> list[str]:
    """Spoolman hex colors -> the firmware's ``color_slotN`` list (upper-case, no '#')."""
    out = []
    for c in color_hexes:
        c = (c or "").strip().lstrip("#").upper()
        if len(c) == 8:  # RRGGBBAA -> drop alpha
            c = c[:6]
        if _HEX_RE.match(c):
            out.append(c)
    return out


def _product(f: Filament) -> str:
    """'Generic PLA+' -> 'PLA+', 'QIDI PLA Basic' -> 'PLA BASIC'."""
    name = f.name.strip()
    if name.upper().startswith(f.vendor.upper() + " "):
        name = name[len(f.vendor) + 1 :]
    return name.strip().upper().replace("-", " ")
