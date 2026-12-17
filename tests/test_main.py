"""Syncer against mocked HTTP: verification, dry run, and active spool tracking."""

import json

import httpx
import pytest
import respx

from qidi_spoolman_sync.config import Config
from qidi_spoolman_sync.main import Syncer
from qidi_spoolman_sync.moonraker import MoonrakerClient
from qidi_spoolman_sync.spoolman import SpoolmanClient

SM = "http://spoolman"
MR = "http://printer"

SPOOLS = [
    {
        "id": 12,
        "location": "QIDI Box Slot 1",
        "archived": False,
        "filament": {"material": "PETG", "color_hex": "060606", "name": "Black", "vendor": {"name": "Sunlu"}},
    },
    {"id": 99, "location": "Shelf", "archived": True, "filament": {"material": "PLA"}},
]


def variables(**over):
    base = {
        "spool_slot0": 0, "filament_slot0": 39, "color_slot0": 2, "vendor_slot0": 0, "slot0": 1,
        "value_t0": "slot0",
    }
    base.update(over)
    return base


def printer_status(vars_, loaded="slot16"):
    return {
        "result": {
            "status": {
                "save_variables": {"variables": vars_},
                "print_stats": {"state": "standby"},
                "box_extras": {"loaded_slot": loaded},
            }
        }
    }


@pytest.fixture
def syncer(tmp_path):
    def make(**over):
        config = Config(
            spoolman_url=SM,
            moonraker_url=MR,
            slot_locations=["QIDI Box Slot 1"],
            state_file=str(tmp_path / "state.json"),
            **over,
        )
        return Syncer(config, SpoolmanClient(SM), MoonrakerClient(MR))

    return make


@respx.mock
def test_writes_then_verifies_then_saves_state(syncer, tmp_path):
    respx.get(f"{SM}/api/v1/spool").respond(json=SPOOLS)
    query = respx.get(f"{MR}/printer/objects/query")
    after = variables(spool_slot0=12, filament_slot0="QFG90", color_slot0=["060606"])
    query.side_effect = [
        httpx.Response(200, json=printer_status(variables())),
        httpx.Response(200, json=printer_status(after)),
    ]
    script = respx.post(f"{MR}/printer/gcode/script").respond(json={"result": "ok"})

    syncer().sync_slots()

    sent = json.loads(script.calls[0].request.content)["script"].splitlines()
    assert "SAVE_VARIABLE VARIABLE=filament_slot0 VALUE=\"'QFG90'\"" in sent
    state = json.loads((tmp_path / "state.json").read_text())
    assert state["slots"]["0"]["filament_id"] == "QFG90"


@respx.mock
def test_unapplied_write_is_not_recorded(syncer, tmp_path, caplog):
    respx.get(f"{SM}/api/v1/spool").respond(json=SPOOLS)
    # Printer says OK but nothing changed (e.g. the command was unknown).
    respx.get(f"{MR}/printer/objects/query").respond(json=printer_status(variables()))
    respx.post(f"{MR}/printer/gcode/script").respond(json={"result": "ok"})

    syncer().sync_slots()

    assert not (tmp_path / "state.json").exists()
    assert "Write not applied" in caplog.text


@respx.mock
def test_dry_run_sends_nothing(syncer, tmp_path, caplog):
    caplog.set_level("INFO")
    respx.get(f"{SM}/api/v1/spool").respond(json=SPOOLS)
    respx.get(f"{MR}/printer/objects/query").respond(json=printer_status(variables()))
    script = respx.post(f"{MR}/printer/gcode/script")

    syncer(dry_run=True).sync_slots()

    assert not script.called
    assert "DRY_RUN would send: SAVE_VARIABLE VARIABLE=filament_slot0" in caplog.text
    assert not (tmp_path / "state.json").exists()


@respx.mock
def test_spoolman_down_skips_everything(syncer):
    respx.get(f"{SM}/api/v1/spool").respond(status_code=502)
    query = respx.get(f"{MR}/printer/objects/query")
    syncer().sync_slots()
    assert not query.called


@respx.mock
def test_active_spool_follows_loaded_slot_once_per_change(syncer):
    respx.get(f"{SM}/api/v1/spool").respond(json=SPOOLS)
    respx.get(f"{MR}/printer/objects/query", params={"save_variables": ""}).respond(
        json=printer_status(variables(spool_slot0=12, filament_slot0="QFG90", color_slot0=["060606"]))
    )
    loaded = respx.get(f"{MR}/printer/objects/query", params={"box_extras": "loaded_slot"})
    loaded.respond(json={"result": {"status": {"box_extras": {"loaded_slot": "slot0"}}}})
    respx.get(f"{MR}/server/spoolman/spool_id").respond(json={"result": {"spool_id": 13}})
    post = respx.post(f"{MR}/server/spoolman/spool_id").respond(json={"result": {"spool_id": 12}})

    s = syncer(tool_macro_variables=False)
    s.sync_slots()
    s.track_active_spool()
    s.track_active_spool()  # same slot: no second request

    assert post.call_count == 1
    assert json.loads(post.calls[0].request.content) == {"spool_id": 12}


@respx.mock
def test_active_spool_cleared_for_unassigned_loaded_slot(syncer):
    respx.get(f"{SM}/api/v1/spool").respond(json=[])
    respx.get(f"{MR}/printer/objects/query", params={"save_variables": ""}).respond(
        json=printer_status(variables())
    )
    respx.get(f"{MR}/printer/objects/query", params={"box_extras": "loaded_slot"}).respond(
        json={"result": {"status": {"box_extras": {"loaded_slot": "slot0"}}}}
    )
    respx.get(f"{MR}/server/spoolman/spool_id").respond(json={"result": {"spool_id": 13}})
    post = respx.post(f"{MR}/server/spoolman/spool_id").respond(json={"result": {"spool_id": None}})

    s = syncer(tool_macro_variables=False, dry_run=False)
    s.sync_slots()
    s.track_active_spool()

    assert json.loads(post.calls[0].request.content) == {}
