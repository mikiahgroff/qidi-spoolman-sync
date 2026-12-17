import pytest

from qidi_spoolman_sync.config import DEFAULT_MATERIAL_ALIASES
from qidi_spoolman_sync.filaments import (
    color_list,
    is_color_list,
    is_filament_code,
    load_filament_db,
    pick_filament,
)

DB = load_filament_db()


def pick(material, vendor=None, name=None):
    choice = pick_filament(DB, material, vendor, name, DEFAULT_MATERIAL_ALIASES)
    return choice.filament.id if choice else None


def test_bundled_table_matches_printer_copy():
    assert len(DB) == 56
    assert DB["QFG90"].name == "Generic PETG"
    assert DB["QFA02"].name == "QIDI PLA Rapido"
    assert all(is_filament_code(code) for code in DB)


@pytest.mark.parametrize(
    "material,expected",
    [
        ("PLA", "QFA90"),
        ("pla", "QFA90"),
        ("PLA+", "QFA91"),  # Generic PLA+ exists, so no collapsing to PLA
        ("PLA Plus", "QFA91"),  # via alias
        ("PETG", "QFG90"),
        ("PETG+", "QFG90"),  # via alias
        ("ABS", "QFB91"),
        ("PC", "QFC90"),
        ("TPU", "QFU91"),
        ("ASA", "QFB01"),  # no Generic ASA: falls back to QIDI
        ("PLA-CF", "QFA50"),
        ("TPU-95A", "QFU91"),  # Generic TPU 95A, by name
    ],
)
def test_material_mapping(material, expected):
    assert pick(material, vendor="Sunlu") == expected


def test_generic_entries_use_vendor_zero_and_qidi_one():
    assert DB["QFG90"].vendor_id == 0
    assert DB["QFA00"].vendor_id == 1


def test_qidi_spool_matches_product_line_by_name():
    assert pick("PLA", vendor="QIDI Tech", name="Rapido Gray") == "QFA02"
    assert pick("PLA", vendor="QIDI", name="Matte Rapido Black") == "QFA03"
    assert pick("PLA", vendor="QIDI", name="Gray") == "QFA00"  # no match -> Basic
    assert pick("PETG", vendor="QIDI", name="Tough") == "QFG03"


def test_unknown_or_missing_material():
    assert pick("UNOBTAINIUM") is None
    assert pick("") is None
    assert pick(None) is None


def test_third_party_vendors_are_never_chosen():
    # Bambu/Polymaker entries exist but their vendor_slot value is unknown.
    assert pick("PLA", vendor="Bambu Lab") == "QFA90"


def test_color_list():
    assert color_list(["#a3a3a0"]) == ["A3A3A0"]
    assert color_list(["112233FF", "445566"]) == ["112233", "445566"]
    assert color_list(["", "nothex"]) == []


def test_color_list_detection():
    assert is_color_list(["060606"])
    assert is_color_list(["E2DFCD", "000000"])
    assert not is_color_list(2)  # old integer colordict key
    assert not is_color_list([])
    assert not is_color_list("060606")
