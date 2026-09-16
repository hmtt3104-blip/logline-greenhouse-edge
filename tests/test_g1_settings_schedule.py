from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from greenhouse_bridge.config import BridgeConfig
from greenhouse_bridge.g1_settings_schedule import G1SettingsScheduleManager
from greenhouse_bridge.models import (
    Greenhouse1ConfigState,
    Greenhouse1SystemConfigState,
    ZoneConfigState,
)


KYIV = ZoneInfo("Europe/Kyiv")


class FakeConfigClient:
    def __init__(self, snapshot: Greenhouse1ConfigState) -> None:
        self.snapshot = snapshot

    def fetch_g1(self) -> Greenhouse1ConfigState:
        return self.snapshot

    def verify_g1_update(self, _target: str, params: dict[str, object]) -> dict[str, object]:
        return params


class FakeController:
    def __init__(self, client: FakeConfigClient) -> None:
        self.client = client
        self.commands = []

    def dispatch(self, command):
        self.commands.append(command)
        if command.target == "g1.zone1":
            self.client.snapshot.zone1.temp_open = float(command.params["openStartTemp"])
        elif command.target == "g1.zone2":
            self.client.snapshot.zone2.temp_open = float(command.params["openStartTemp"])
        elif command.target == "g1.system":
            self.client.snapshot.system.extra_close_sec = float(command.params["extraCloseMs"])
        return SimpleNamespace(http_status=200)


class G1SettingsScheduleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.config = BridgeConfig(
            telegram_bot_token="test",
            telegram_chat_id="test",
            mqtt_host="127.0.0.1",
            mqtt_port=1883,
            g1_schedule_enabled=True,
            g1_schedule_state_file=str(Path(self.temp_dir.name) / "state.json"),
        )
        self.snapshot = Greenhouse1ConfigState(
            zone1=ZoneConfigState(temp_open=23.0),
            zone2=ZoneConfigState(temp_open=23.0),
            system=Greenhouse1SystemConfigState(extra_close_sec=5.0),
        )
        self.client = FakeConfigClient(self.snapshot)
        self.controller = FakeController(self.client)
        self.manager = G1SettingsScheduleManager(
            config=self.config,
            state_store=SimpleNamespace(g1=SimpleNamespace(router_url="http://g1")),
            controller_http=self.controller,
            device_config_http=self.client,
        )
        self.uptime_ms = 100_000
        self.manager._fetch_uptime_ms = lambda _url: self.uptime_ms

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_morning_sets_both_zones_and_tighten_without_motion(self) -> None:
        changed = self.manager.reconcile(datetime(2026, 9, 16, 6, 0, tzinfo=KYIV))
        self.assertTrue(changed)
        self.assertEqual(17.0, self.snapshot.zone1.temp_open)
        self.assertEqual(17.0, self.snapshot.zone2.temp_open)
        self.assertEqual(150.0, self.snapshot.system.extra_close_sec)
        self.assertTrue(all(command.action == "update_config" for command in self.controller.commands))
        self.assertNotIn("extra_close", {command.action for command in self.controller.commands})

    def test_manual_temperature_override_survives_until_next_slot(self) -> None:
        self.manager.reconcile(datetime(2026, 9, 16, 6, 0, tzinfo=KYIV))
        self.controller.commands.clear()
        self.snapshot.zone1.temp_open = 18.0
        changed = self.manager.reconcile(datetime(2026, 9, 16, 10, 0, tzinfo=KYIV))
        self.assertFalse(changed)
        self.assertEqual(18.0, self.snapshot.zone1.temp_open)
        self.assertEqual([], self.controller.commands)

    def test_afternoon_slot_sets_both_zones_to_twenty(self) -> None:
        self.manager.reconcile(datetime(2026, 9, 16, 6, 0, tzinfo=KYIV))
        self.controller.commands.clear()
        changed = self.manager.reconcile(datetime(2026, 9, 16, 15, 0, tzinfo=KYIV))
        self.assertTrue(changed)
        self.assertEqual(20.0, self.snapshot.zone1.temp_open)
        self.assertEqual(20.0, self.snapshot.zone2.temp_open)
        self.assertEqual({"g1.zone1", "g1.zone2"}, {c.target for c in self.controller.commands})

    def test_controller_reboot_reapplies_current_slot(self) -> None:
        self.manager.reconcile(datetime(2026, 9, 16, 15, 0, tzinfo=KYIV))
        self.controller.commands.clear()
        self.snapshot.zone1.temp_open = 23.0
        self.snapshot.zone2.temp_open = 23.0
        self.snapshot.system.extra_close_sec = 5.0
        self.uptime_ms = 1_000
        changed = self.manager.reconcile(datetime(2026, 9, 16, 16, 0, tzinfo=KYIV))
        self.assertTrue(changed)
        self.assertEqual(20.0, self.snapshot.zone1.temp_open)
        self.assertEqual(20.0, self.snapshot.zone2.temp_open)
        self.assertEqual(150.0, self.snapshot.system.extra_close_sec)


if __name__ == "__main__":
    unittest.main()
