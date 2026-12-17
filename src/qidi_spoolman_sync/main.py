from __future__ import annotations

import logging
import signal
import threading
import time

from .config import Config, ConfigError
from .filaments import load_filament_db
from .moonraker import MoonrakerClient, MoonrakerError
from .spoolman import SpoolmanClient, SpoolmanError
from .state import load_state, save_state
from .sync import SlotMapping, decide_active_spool, resolve_slots, run_sync_cycle

logger = logging.getLogger("qidi_spoolman_sync")

TOOL_MACRO_HINT = (
    "Fluidd tool display disabled: gcode_macro T0..T{last} have no color/spool_id/active "
    "variables. Install qidi_spoolman_sync.cfg and add [include qidi_spoolman_sync.cfg] at the "
    "end of printer.cfg (a QIDI firmware update can remove that line)."
)


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)


class Syncer:
    def __init__(self, config: Config, spoolman: SpoolmanClient, moonraker: MoonrakerClient):
        self.config = config
        self.spoolman = spoolman
        self.moonraker = moonraker
        self.filament_db = load_filament_db(config.filament_db_file or None)
        self.mapping: SlotMapping | None = None
        self._last_warnings: set[str] = set()
        self._tool_hint_logged = False
        self._active_key: tuple | None = None

    # -- slot sync (every POLL_INTERVAL) -------------------------------------------------

    def sync_slots(self) -> None:
        try:
            spools = self.spoolman.get_spools()
        except SpoolmanError as e:
            logger.warning("Skipping cycle: %s", e)
            return
        self.mapping, _ = resolve_slots(spools, self.config)

        try:
            printer_state = self.moonraker.get_printer_state(len(self.config.slot_locations))
        except MoonrakerError as e:
            logger.warning("Skipping cycle: %s", e)
            return

        state = load_state(self.config.state_file)
        result = run_sync_cycle(spools, printer_state, state, self.filament_db, self.config)

        for line in result.info:
            logger.info(line)
        self._log_warnings(result.warnings)
        if result.tool_macros_missing and not self._tool_hint_logged:
            logger.warning(TOOL_MACRO_HINT.format(last=len(self.config.slot_locations) - 1))
            self._tool_hint_logged = True

        if not result.commands:
            if result.new_state != state and not self.config.dry_run:
                save_state(self.config.state_file, result.new_state)
            return

        if self.config.dry_run:
            for command in result.commands:
                logger.info("DRY_RUN would send: %s", command)
            return

        try:
            self.moonraker.run_gcode_script("\n".join(result.commands))
        except MoonrakerError as e:
            logger.warning("Not saving state, printer did not accept the commands: %s", e)
            return

        if result.expected and not self._verify(result.expected):
            return
        save_state(self.config.state_file, result.new_state)

    def _verify(self, expected: dict) -> bool:
        """Klipper answers OK even for unknown commands, so read the values back."""
        try:
            actual = self.moonraker.get_save_variables()
        except MoonrakerError as e:
            logger.warning("Could not verify writes, not saving state: %s", e)
            return False
        wrong = {k: (v, actual.get(k)) for k, v in expected.items() if actual.get(k) != v}
        if wrong:
            for name, (want, got) in sorted(wrong.items()):
                logger.error("Write not applied: %s should be %r but printer has %r", name, want, got)
            return False
        logger.info("Printer confirmed %d variable(s)", len(expected))
        return True

    def _log_warnings(self, warnings: list[str]) -> None:
        current = set(warnings)
        for line in warnings:
            if line not in self._last_warnings:
                logger.warning(line)
        for line in self._last_warnings - current:
            logger.info("resolved: %s", line)
        self._last_warnings = current

    # -- active spool (every ACTIVE_SPOOL_POLL_INTERVAL) ---------------------------------

    def track_active_spool(self) -> None:
        if self.mapping is None:
            return
        try:
            loaded = self.moonraker.get_loaded_slot()
        except MoonrakerError as e:
            logger.debug("Active spool check skipped: %s", e)
            return

        decision = decide_active_spool(loaded, self.mapping, self.config)
        key = (loaded, decision.action, decision.spool_id)
        if key == self._active_key:
            return

        if decision.action == "leave":
            logger.info("Active spool left as is: %s", decision.reason)
            self._active_key = key
            return

        target = decision.spool_id if decision.action == "set" else None
        try:
            current = self.moonraker.get_active_spool()
        except MoonrakerError as e:
            logger.warning("Active spool check skipped: %s", e)
            return
        if current == target:
            logger.info("Active spool already %s (%s)", target, decision.reason)
            self._active_key = key
            return

        if self.config.dry_run:
            logger.info("DRY_RUN would set active spool %s -> %s (%s)", current, target, decision.reason)
            self._active_key = key
            return
        try:
            self.moonraker.set_active_spool(target)
        except MoonrakerError as e:
            logger.warning("Could not set active spool: %s", e)
            return
        logger.info("Active spool %s -> %s (%s)", current, target, decision.reason)
        self._active_key = key


def main() -> None:
    try:
        config = Config.from_env()
    except ConfigError as e:
        logging.basicConfig(level=logging.ERROR)
        logger.error(str(e))
        raise SystemExit(1) from e

    configure_logging(config.log_level)
    logger.info(
        "Starting qidi-spoolman-sync (poll %ss, active spool tracking %s every %ss, dry_run=%s)",
        config.poll_interval,
        "on" if config.active_spool_tracking else "off",
        config.active_spool_poll_interval,
        config.dry_run,
    )

    spoolman = SpoolmanClient(config.spoolman_url)
    moonraker = MoonrakerClient(config.moonraker_url, config.moonraker_api_key)
    syncer = Syncer(config, spoolman, moonraker)

    stop_event = threading.Event()

    def handle_signal(signum, frame) -> None:
        logger.info("Received signal %s, shutting down", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    next_sync = 0.0
    try:
        while not stop_event.is_set():
            now = time.monotonic()
            if now >= next_sync:
                next_sync = now + config.poll_interval
                try:
                    syncer.sync_slots()
                except Exception:
                    logger.exception("Unhandled error in sync cycle, continuing")
            if config.active_spool_tracking:
                try:
                    syncer.track_active_spool()
                except Exception:
                    logger.exception("Unhandled error tracking active spool, continuing")
                wait = config.active_spool_poll_interval
            else:
                wait = next_sync - time.monotonic()
            stop_event.wait(max(0.5, min(wait, next_sync - time.monotonic())))
    finally:
        spoolman.close()
        moonraker.close()


if __name__ == "__main__":
    main()
