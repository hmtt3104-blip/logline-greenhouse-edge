from __future__ import annotations

import unittest
from types import SimpleNamespace
from urllib.parse import parse_qs

from greenhouse_bridge.config import BridgeConfig
from greenhouse_bridge.controller_http import HttpController
from greenhouse_bridge.device_config_http import DeviceConfigHttpClient
from greenhouse_bridge.firebase_sync import build_g1_settings_payload
from greenhouse_bridge.models import CommandRequest


G1_HTML = """
<form method='POST' action='/config'>
  <input type='hidden' name='scope' value='serviceMotor'>
  <input name='serviceMotorMs' value='120.0'>
</form>
<form method='POST' action='/config'>
  <input type='hidden' name='scope' value='z1'>
  <input name='openStartTemp' value='20.0'>
  <input name='tempStep' value='0.5'>
  <input name='closeHysteresis' value='2.0'>
  <input name='maxTemp' value='32.0'>
</form>
<form method='POST' action='/config'>
  <input type='hidden' name='scope' value='z2'>
  <input name='openStartTemp' value='21.0'>
  <input name='tempStep' value='0.6'>
  <input name='closeHysteresis' value='2.1'>
  <input name='maxTemp' value='31.0'>
</form>
<form method='POST' action='/config'>
  <input type='hidden' name='scope' value='global'>
  <input name='dhtReadMs' value='2.5'>
  <input name='moveMs' value='5.0'>
  <input name='pauseMs' value='10.0'>
  <input name='startupCloseMs' value='10.0'>
  <input name='switchMs' value='1.0'>
  <input name='extraCloseMs' value='60.0'>
  <input name='fullTravelMs' value='120.0'>
  <select name='enableWindAlarm'>
    <option value='1'>Yes</option><option value='0' selected>No</option>
  </select>
  <input name='windAlarmThreshold' value='3000'>
  <select name='enableRainAlarm'>
    <option value='1'>Yes</option><option value='0' selected>No</option>
  </select>
  <input name='rainAlarmThreshold' value='3000'>
  <select name='enableWaterMonitor'>
    <option value='1'>Yes</option><option value='0' selected>No</option>
  </select>
</form>
"""


def state_store(router_url: str | None = "http://192.168.0.109") -> SimpleNamespace:
    return SimpleNamespace(
        g1=SimpleNamespace(router_url=router_url),
        g2=SimpleNamespace(router_url="http://192.168.0.23"),
    )


def command(target: str, params: dict[str, object]) -> CommandRequest:
    return CommandRequest(
        cmd_id="test",
        seq=1,
        ts="2026-09-13T00:00:00Z",
        ttl_sec=90,
        target=target,
        action="update_config",
        params=params,
    )


class G1SettingsContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = BridgeConfig(
            telegram_bot_token="test",
            telegram_chat_id="test",
            mqtt_host="127.0.0.1",
            mqtt_port=1883,
            greenhouse1_base_url="http://192.168.0.48",
            greenhouse2_base_url="http://192.168.0.20",
        )
        self.store = state_store()

    def test_parser_reads_all_20_requested_g1_fields(self) -> None:
        client = DeviceConfigHttpClient(self.config, self.store, 1.0)
        forms = client._extract_forms(G1_HTML)
        parsed = client._parse_g1_forms(forms)
        values = (
            *vars_without_slots(parsed.zone1),
            *vars_without_slots(parsed.zone2),
            *vars_without_slots(parsed.system),
        )
        self.assertEqual(20, len(values))
        self.assertTrue(all(value is not None for value in values))
        self.assertEqual(3000, parsed.system.wind_alarm_threshold_adc)
        self.assertEqual(3000, parsed.system.rain_alarm_threshold_adc)

    def test_zone_translation_and_metadata_filter(self) -> None:
        controller = HttpController(self.config, self.store)
        url, body, label = controller._build_config_request(
            command(
                "g1.zone1",
                {
                    "tempOpen": 20.0,
                    "tempStep": 0.5,
                    "hystClose": 2.0,
                    "maxTempCap": 32.0,
                    "android_action": "update_config",
                },
            )
        )
        self.assertEqual("http://192.168.0.109/config", url)
        self.assertEqual("config:g1.zone1", label)
        self.assertEqual(
            {
                "scope": ["z1"],
                "openStartTemp": ["20.0"],
                "tempStep": ["0.5"],
                "closeHysteresis": ["2.0"],
                "maxTemp": ["32.0"],
            },
            parse_qs(body.decode()),
        )

    def test_system_translation_uses_seconds_and_adc_keys(self) -> None:
        controller = HttpController(self.config, self.store)
        _, body, _ = controller._build_config_request(
            command(
                "g1.system",
                {
                    "sensorMs": 2.5,
                    "moveMs": 5.0,
                    "initCloseMs": 10.0,
                    "enableWind": False,
                    "windAlarmThreshold": 3000,
                    "rainAlarmThreshold": 3000,
                },
            )
        )
        self.assertEqual(
            {
                "scope": ["global"],
                "dhtReadMs": ["2.5"],
                "moveMs": ["5.0"],
                "startupCloseMs": ["10.0"],
                "enableWindAlarm": ["0"],
                "windAlarmThreshold": ["3000"],
                "rainAlarmThreshold": ["3000"],
            },
            parse_qs(body.decode()),
        )

    def test_whitelist_covers_all_20_g1_settings(self) -> None:
        controller = HttpController(self.config, self.store)
        zone_params = {
            "openStartTemp": 20.0,
            "tempStep": 0.5,
            "closeHysteresis": 2.0,
            "maxTemp": 32.0,
        }
        system_params = {
            "dhtReadMs": 2.5,
            "moveMs": 5.0,
            "pauseMs": 10.0,
            "startupCloseMs": 10.0,
            "switchMs": 1.0,
            "extraCloseMs": 60.0,
            "fullTravelMs": 120.0,
            "enableWindAlarm": False,
            "windAlarmThreshold": 3000,
            "enableRainAlarm": False,
            "rainAlarmThreshold": 3000,
            "enableWaterMonitor": False,
        }
        accepted = 0
        for target in ("g1.zone1", "g1.zone2"):
            _, body, _ = controller._build_config_request(command(target, zone_params))
            accepted += len(parse_qs(body.decode())) - 1
        _, body, _ = controller._build_config_request(command("g1.system", system_params))
        accepted += len(parse_qs(body.decode())) - 1
        self.assertEqual(20, accepted)

    def test_misleading_old_threshold_units_are_rejected(self) -> None:
        controller = HttpController(self.config, self.store)
        with self.assertRaisesRegex(ValueError, "windAlarmMps"):
            controller._build_config_request(
                command("g1.system", {"moveMs": 5.0, "windAlarmMps": 12.0})
            )

    def test_g1_settings_never_use_configured_fallback(self) -> None:
        controller = HttpController(self.config, state_store(None))
        with self.assertRaisesRegex(ValueError, "live router_url"):
            controller._build_config_request(command("g1.zone1", {"tempStep": 0.5}))

    def test_read_back_matches_effective_values(self) -> None:
        client = DeviceConfigHttpClient(self.config, self.store, 1.0)
        client._fetch_root_html = lambda _: G1_HTML
        verified = client.verify_g1_update(
            "g1.system",
            {
                "sensorMs": 2.5,
                "moveMs": 5.0,
                "enableWind": False,
                "windAlarmThreshold": 3000,
            },
        )
        self.assertEqual(4, len(verified))

    def test_read_back_mismatch_fails(self) -> None:
        client = DeviceConfigHttpClient(self.config, self.store, 1.0)
        client._fetch_root_html = lambda _: G1_HTML
        with self.assertRaisesRegex(ValueError, "read-back mismatch"):
            client.verify_g1_update("g1.zone1", {"tempStep": 0.7})

    def test_hardware_capabilities_are_explicitly_false(self) -> None:
        client = DeviceConfigHttpClient(self.config, self.store, 1.0)
        self.assertEqual(
            {"windControl": False, "rainControl": False, "waterControl": False},
            client.g1_capabilities(),
        )

    def test_firebase_g1_settings_path_and_payload_contract(self) -> None:
        client = DeviceConfigHttpClient(self.config, self.store, 1.0)
        parsed = client._parse_g1_forms(client._extract_forms(G1_HTML))
        payload = build_g1_settings_payload(
            parsed,
            source="raspberry_greenhouse_bridge",
            updated_at="2026-09-13T10:00:00Z",
            router_url="http://192.168.0.109",
            stale_after_sec=180,
            capabilities=client.g1_capabilities(),
        )

        self.assertEqual("greenhouses/g1/settings", self.config.firebase_g1_settings_path)
        self.assertEqual(1, payload["schema_version"])
        self.assertEqual("g1", payload["controller"]["identity"])
        self.assertEqual("http://192.168.0.109", payload["controller"]["router_url"])
        self.assertEqual("seconds", payload["units"]["timers"])
        self.assertEqual("celsius", payload["units"]["temperature"])
        self.assertEqual(0.5, payload["values"]["zone1"]["tempStep"])
        self.assertEqual(0.6, payload["values"]["zone2"]["tempStep"])
        self.assertEqual(5.0, payload["values"]["general"]["moveMs"])
        self.assertEqual(120.0, payload["values"]["serviceMotor"]["serviceMotorMs"])
        self.assertFalse(payload["supported"]["wind"])
        self.assertFalse(payload["supported"]["rain"])
        self.assertFalse(payload["supported"]["water"])

    def test_g2_request_contract_is_unchanged(self) -> None:
        controller = HttpController(self.config, self.store)
        url, body, label = controller._build_config_request(
            command("g2", {"tempOpen": 25.0, "sensorMs": 2.0})
        )
        self.assertEqual("http://192.168.0.23/config", url)
        self.assertEqual("config:g2", label)
        self.assertEqual(
            {"tempOpen": ["25.0"], "sensorMs": ["2.0"]},
            parse_qs(body.decode()),
        )


def vars_without_slots(value: object) -> tuple[object, ...]:
    return tuple(getattr(value, field) for field in value.__dataclass_fields__)


if __name__ == "__main__":
    unittest.main()
