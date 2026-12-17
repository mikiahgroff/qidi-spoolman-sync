import ast
import configparser
import shlex
from pathlib import Path

import pytest

from qidi_spoolman_sync.config import Config
from qidi_spoolman_sync.filaments import load_filament_db
from qidi_spoolman_sync.spoolman import Spool
from qidi_spoolman_sync.sync import (
    STATE_VERSION,
    decide_active_spool,
    literal,
    resolve_slots,
    run_sync_cycle,
)

FIXTURES = Path(__file__).parent / "fixtures"
DB = load_filament_db()


def real_variables():
    """saved_variables.cfg captured from the Q2 on the new firmware (before any bad writes)."""
    parser = configparser.ConfigParser()
    parser.read_string((FIXTURES / "saved_variables.cfg").read_text())
    values = {k: ast.literal_eval(v) for k, v in parser["Variables"].items()}
    # The capture still holds spool ids the deleted macros set; start each test clean.
    return values | {f"spool_slot{n}": 0 for n in range(4)}


def make_config(**overrides):
    defaults = dict(spoolman_url="http://spoolman", moonraker_url="http://printer")
    defaults.update(overrides)
    return Config(**defaults)


def make_spool(id, slot=None, material="PETG", colors=("060606",), vendor="Sunlu", name="Black", location=None):
    if location is None and slot is not None:
        location = f"QIDI Box Slot {slot + 1}"
    return Spool(
        id=id, location=location, material=material, color_hexes=list(colors), vendor=vendor, filament_name=name
    )


def printer(variables, print_state="standby", loaded_slot="slot16", macros=None):
    state = {
        "save_variables": {"variables": variables},
        "print_stats": {"state": print_state},
        "box_extras": {"loaded_slot": loaded_slot},
    }
    state.update(macros or {})
    return state


def v2(slots):
    return {"version": STATE_VERSION, "slots": slots}


def run(spools, variables, state=None, **kw):
    config = kw.pop("config", None) or make_config(tool_macro_variables=False)
    return run_sync_cycle(spools, printer(variables, **kw), state or v2({}), DB, config)


def klipper_parse(command):
    """Parse a command the way this Klipper does: shlex split, then literal_eval VALUE."""
    name, rest = command.split(" ", 1)
    params = dict(arg.split("=", 1) for arg in shlex.split(rest))
    return name, params, ast.literal_eval(params["VALUE"])


# --- the firmware value format ---------------------------------------------------------


def test_commands_round_trip_through_klippers_parser():
    spools = [make_spool(12, slot=0, colors=("060606", "FFFFFF"))]
    result = run(spools, {"spool_slot0": 0, "slot0": 1})
    parsed = {klipper_parse(c)[1]["VARIABLE"]: klipper_parse(c)[2] for c in result.commands}
    assert parsed == {
        "spool_slot0": 12,
        "filament_slot0": "QFG90",
        "vendor_slot0": 0,
        "color_slot0": ["060606", "FFFFFF"],
    }
    assert result.expected == parsed


def test_literal_refuses_double_quotes():
    with pytest.raises(ValueError):
        literal('a"b')


def test_never_writes_firmware_owned_variables():
    spools = [make_spool(i + 1, slot=i) for i in range(4)]
    result = run(spools, real_variables())
    for c in result.commands:
        var = klipper_parse(c)[1]["VARIABLE"]
        assert var.startswith(("spool_slot", "filament_slot", "vendor_slot", "color_slot")), var


# --- repair of the old service's integer writes ----------------------------------------


def test_old_integer_values_are_repaired_even_when_state_says_done():
    variables = real_variables() | {
        "filament_slot0": 39, "color_slot0": 2, "vendor_slot0": 0, "spool_slot0": 12,
    }
    old_state = {"slots": {"0": {"spool_id": 12, "material": "PETG", "color_hex": "000000"}}}
    result = run([make_spool(12, slot=0, colors=("000000",))], variables, state=old_state)
    assert 'SAVE_VARIABLE VARIABLE=filament_slot0 VALUE="\'QFG90\'"' in result.commands
    assert "SAVE_VARIABLE VARIABLE=color_slot0 VALUE=\"['000000']\"" in result.commands
    assert any("repair" in line for line in result.info)


def test_old_state_file_format_is_ignored():
    variables = real_variables() | {"spool_slot0": 12}
    result = run([make_spool(12, slot=0)], variables, state={"slots": {"0": {"spool_id": 12}}})
    assert result.new_state["version"] == STATE_VERSION


# --- edge-triggered filament info ------------------------------------------------------


def test_first_run_trusts_valid_printer_info_for_unchanged_spool():
    variables = real_variables() | {"spool_slot0": 7}
    result = run([make_spool(7, slot=0, colors=("FF0000",))], variables, state={})
    assert result.commands == []
    assert result.new_state["slots"]["0"]["spool_id"] == 7


def test_nfc_rewrite_is_not_fought():
    # We wrote Generic PETG; the Box's RFID reader then set QIDI PETG Basic. Spoolman unchanged.
    stored = {"0": {"spool_id": 7, "filament_id": "QFG90", "colors": ["060606"]}}
    variables = real_variables() | {"spool_slot0": 7, "filament_slot0": "QFG00", "vendor_slot0": 1}
    result = run([make_spool(7, slot=0)], variables, state=v2(stored))
    assert result.commands == []


def test_spool_moved_into_slot_writes_mapping_and_filament():
    variables = real_variables() | {"spool_slot1": 0}
    result = run([make_spool(9, slot=1, material="PLA", colors=("933530",))], variables)
    assert result.commands == [
        "SAVE_VARIABLE VARIABLE=spool_slot1 VALUE=\"9\"",
        "SAVE_VARIABLE VARIABLE=filament_slot1 VALUE=\"'QFA90'\"",
        "SAVE_VARIABLE VARIABLE=vendor_slot1 VALUE=\"0\"",
        "SAVE_VARIABLE VARIABLE=color_slot1 VALUE=\"['933530']\"",
    ]


def test_spool_moved_out_only_clears_mapping():
    stored = {"0": {"spool_id": 7, "filament_id": "QFG90", "colors": ["060606"]}}
    variables = real_variables() | {"spool_slot0": 7}
    result = run([], variables, state=v2(stored))
    assert result.commands == ['SAVE_VARIABLE VARIABLE=spool_slot0 VALUE="0"']


def test_filament_edited_in_spoolman_rewrites_info():
    stored = {"0": {"spool_id": 7, "filament_id": "QFG90", "colors": ["060606"]}}
    variables = real_variables() | {"spool_slot0": 7}
    result = run([make_spool(7, slot=0, colors=("FFFFFF",))], variables, state=v2(stored))
    assert "SAVE_VARIABLE VARIABLE=color_slot0 VALUE=\"['FFFFFF']\"" in result.commands
    assert any("edited" in line for line in result.info)


def test_no_color_in_spoolman_leaves_printer_color():
    variables = real_variables() | {"spool_slot0": 0}
    result = run([make_spool(7, slot=0, colors=())], variables)
    assert not any("color_slot0" in c for c in result.commands)
    assert any("filament_slot0" in c for c in result.commands)


def test_printing_defers_filament_info_but_not_mapping():
    variables = real_variables() | {"spool_slot0": 0}
    result = run([make_spool(7, slot=0)], variables, print_state="printing")
    assert result.commands == ['SAVE_VARIABLE VARIABLE=spool_slot0 VALUE="7"']
    assert "0" not in result.new_state["slots"]  # retried once idle


def test_unknown_material_still_writes_mapping():
    variables = real_variables() | {"spool_slot0": 0}
    result = run([make_spool(7, slot=0, material="UNOBTAINIUM")], variables)
    assert result.commands == ['SAVE_VARIABLE VARIABLE=spool_slot0 VALUE="7"']
    assert any("firmware filament table" in w for w in result.warnings)


def test_location_conflict_means_no_writes_for_that_slot():
    spools = [make_spool(1, slot=0), make_spool(2, slot=0)]
    result = run(spools, real_variables() | {"spool_slot0": 0})
    assert not any("slot0" in c for c in result.commands)
    assert any("conflict" in w for w in result.warnings)


def test_spool_assigned_to_empty_slot_warns():
    result = run([make_spool(7, slot=2)], real_variables() | {"spool_slot2": 7})
    assert any("nothing is loaded" in w for w in result.warnings)


def test_external_spool_slot_is_synced_when_configured():
    config = make_config(external_location="QIDI External", tool_macro_variables=False)
    spool = make_spool(13, location="QIDI External", material="PLA", colors=("FAFAFA",))
    variables = real_variables() | {"filament_slot16": 1}
    result = run([spool], variables, config=config)
    assert "SAVE_VARIABLE VARIABLE=filament_slot16 VALUE=\"'QFA90'\"" in result.commands


# --- Fluidd tool buttons ---------------------------------------------------------------


def macros(**per_tool):
    base = {f"gcode_macro T{n}": {"color": "", "spool_id": None, "active": False} for n in range(4)}
    for name, values in per_tool.items():
        base[f"gcode_macro {name}"].update(values)
    return base


def test_tool_macros_follow_value_t_mapping_and_loaded_slot():
    config = make_config()
    variables = real_variables() | {"spool_slot0": 12, "spool_slot1": 13}  # value_t0 = 'slot1'
    spools = [make_spool(12, slot=0, colors=("111111",)), make_spool(13, slot=1, colors=("222222",))]
    result = run_sync_cycle(
        spools, printer(variables, loaded_slot="slot1", macros=macros()), v2({}), DB, config
    )
    tool_cmds = [c for c in result.commands if c.startswith("SET_GCODE_VARIABLE")]
    assert "SET_GCODE_VARIABLE MACRO=T0 VARIABLE=color VALUE=\"'222222'\"" in tool_cmds
    assert 'SET_GCODE_VARIABLE MACRO=T0 VARIABLE=spool_id VALUE="13"' in tool_cmds
    assert 'SET_GCODE_VARIABLE MACRO=T0 VARIABLE=active VALUE="True"' in tool_cmds
    # T2/T3 point at empty, unassigned slots: nothing to change from the defaults.
    assert not any("MACRO=T2" in c or "MACRO=T3" in c for c in tool_cmds)
    for c in tool_cmds:
        klipper_parse(c)


def test_tool_macros_unchanged_means_no_commands():
    config = make_config()
    variables = real_variables() | {"spool_slot0": 12, "spool_slot1": 13}
    spools = [make_spool(12, slot=0, colors=("060606",)), make_spool(13, slot=1, colors=("060606",))]
    current = macros(
        T0={"color": "060606", "spool_id": 13, "active": False},
        T1={"color": "060606", "spool_id": 13, "active": False},
    )
    result = run_sync_cycle(spools, printer(variables, macros=current), {}, DB, config)
    assert result.commands == []


def test_missing_tool_macro_variables_flagged_not_fatal():
    config = make_config()
    variables = real_variables() | {"spool_slot0": 0}
    result = run_sync_cycle(
        [make_spool(7, slot=0)], printer(variables, macros={"gcode_macro T0": {}}), {}, DB, config
    )
    assert result.tool_macros_missing
    assert not any(c.startswith("SET_GCODE_VARIABLE") for c in result.commands)
    assert any("filament_slot0" in c for c in result.commands)


# --- active spool ----------------------------------------------------------------------


def mapping_for(spools, **cfg):
    config = make_config(**cfg)
    return resolve_slots(spools, config)[0], config


@pytest.mark.parametrize(
    "loaded,action,spool_id",
    [
        ("slot0", "set", 12),
        ("slot1", "clear", None),  # loaded but nothing in Spoolman: stop charging the old spool
        ("slot16", "leave", None),  # external holder, no location configured
        ("slot-1", "leave", None),
        (None, "leave", None),
        ("", "leave", None),
    ],
)
def test_decide_active_spool(loaded, action, spool_id):
    mapping, config = mapping_for([make_spool(12, slot=0)])
    decision = decide_active_spool(loaded, mapping, config)
    assert (decision.action, decision.spool_id) == (action, spool_id)


def test_active_spool_external_holder_when_configured():
    spool = make_spool(13, location="QIDI External")
    mapping, config = mapping_for([spool], external_location="QIDI External")
    assert decide_active_spool("slot16", mapping, config).spool_id == 13


def test_active_spool_conflict_leaves_it():
    mapping, config = mapping_for([make_spool(1, slot=0), make_spool(2, slot=0)])
    assert decide_active_spool("slot0", mapping, config).action == "leave"
