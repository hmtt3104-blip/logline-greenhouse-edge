from __future__ import annotations

import unittest
from types import SimpleNamespace
from urllib.parse import parse_qs

from greenhouse_bridge.config import BridgeConfig
from greenhouse_bridge.controller_http import HttpController
from greenhouse_bridge.device_config_http import DeviceConfigHttpClient
from greenhouse_bridge.firebase_sync import build_g2_settings_payload
from greenhouse_bridge.models import CommandRequest


G2_HTML = """
<form method='POST' action='/config'>
  <input name='tempOpen' value='25.0'>
  <input name='tempStep' value='0.5'>
  <input name='hystClose' value='4.0'>
  <input name='maxTempCap' value='30.0'>
  <input name='sensorMs' value='2.0'>
  <input name='moveMs' value='10.0'>
  <input name='pauseMs' value='10.0'>
  <input name='initCloseMs' value='10.0'>
  <input name='switchMs' value='1.0'>
  <input name='extraCloseMs' value='140.0'>
</form>
"""


def state_store(router_url: str | None = "http://192.168.0.23") -> SimpleNamespace:
    return SimpleNamespace(
        g1=SimpleNamespace(router_url="http://192.168.0.109"),
        g2=SimpleNamespace(router_url=router_url),
    )


def command(params: dict[str, object]) -> CommandRequest:
    return CommandRequest(
        cmd_id="g2-test",
        seq=1,
        ts="2026-09-13T00:00:00Z",
        ttl_sec=90,
        target="g2",
        action="update_config",
        params=params,
    )


class G2SettingsContractTests(unittest.TestCase):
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

    def test_parser_reads_real_ten_field_g2_schema(self) -> None:
        client = DeviceConfigHttpClient(self.config, self.store, 1.0)
        parsed = client._parse_g2_html(G2_HTML)
        values = tuple(
            getattr(parsed, field) for field in parsed.__dataclass_fields__
        )
        self.assertEqual(10, len(values))
        self.assertTrue(all(value is not None for value in values))
        self.assertEqual(25.0, parsed.temp_open)
        self.assertEqual(140.0, parsed.extra_close_sec)

    def test_write_uses_exact_g2_fields_without_scope(self) -> None:
        controller = HttpController(self.config, self.store)
        requested = {
            "tempOpen": 25.0,
            "tempStep": 0.5,
            "hystClose": 4.0,
            "maxTempCap": 30.0,
            "sensorMs": 2.0,
            "moveMs": 10.0,
            "pauseMs": 10.0,
            "initCloseMs": 10.0,
            "switchMs": 1.0,
            "extraCloseMs": 140.0,
        }
        url, body, label = controller._build_config_request(command(requested))
        self.assertEqual("http://192.168.0.23/config", url)
        self.assertEqual("config:g2", label)
        self.assertEqual(
            {key: [str(value)] for key, value in requested.items()},
            parse_qs(body.decode()),
        )

    def test_g2_settings_never_use_stale_configured_fallback(self) -> None:
        controller = HttpController(self.config, state_store(None))
        with self.assertRaisesRegex(ValueError, "live router_url"):
            controller._build_config_request(command({"tempStep": 0.5}))

    def test_read_back_matches_and_returns_effective_values(self) -> None:
        client = DeviceConfigHttpClient(self.config, self.store, 1.0)
        client._fetch_root_html = lambda _: G2_HTML
        verified = client.verify_g2_update(
            {
                "tempOpen": 25.0,
                "tempStep": 0.5,
                "moveMs": 10.0,
                "android_action": "update_config",
            }
        )
        self.assertEqual(
            {"tempOpen": 25.0, "tempStep": 0.5, "moveMs": 10.0},
            verified,
        )

    def test_read_back_mismatch_fails(self) -> None:
        client = DeviceConfigHttpClient(self.config, self.store, 1.0)
        client._fetch_root_html = lambda _: G2_HTML
        with self.assertRaisesRegex(ValueError, "G2 settings read-back mismatch"):
            client.verify_g2_update({"tempStep": 0.7})

    def test_firebase_g2_snapshot_contract(self) -> None:
        client = DeviceConfigHttpClient(self.config, self.store, 1.0)
        parsed = client._parse_g2_html(G2_HTML)
        payload = build_g2_settings_payload(
            parsed,
            source="raspberry_greenhouse_bridge",
            updated_at="2026-09-13T12:00:00Z",
            router_url="http://192.168.0.23",
            stale_after_sec=180,
        )
        self.assertEqual("greenhouses/g2/settings", self.config.firebase_g2_settings_path)
        self.assertEqual("g2", payload["controller"]["identity"])
        self.assertEqual("seconds", payload["units"]["timers"])
        self.assertEqual(25.0, payload["values"]["zone"]["tempOpen"])
        self.assertEqual(2.0, payload["values"]["general"]["sensorMs"])
        self.assertTrue(payload["supported"]["persistent"])


if __name__ == "__main__":
    unittest.main()
