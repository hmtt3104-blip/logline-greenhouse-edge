from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from greenhouse_bridge.crypto import CryptoBox
from greenhouse_bridge.tuya_bridge import TuyaBridge
from greenhouse_bridge.tuya_devices import Cycle, Device, TuyaDevices, decode_cycles, encode_cycles


def cycle_params():
    return {"slot": 0, "days": 127, "start_minute": 480, "end_minute": 1080,
            "on_minutes": 15, "off_minutes": 15}


def test_cycle_edit_preserves_other_programs():
    original = [(0, Cycle(False, 127, 500, 600, 10, 30)),
                (0, Cycle(False, 62, 600, 660, 5, 10))]
    settings = TuyaDevices._changes("cycle_set", cycle_params(), {"41": encode_cycles(original)})
    changed = decode_cycles(settings["41"])
    assert changed[0] == (0, Cycle(True, 127, 480, 1080, 15, 15))
    assert changed[1] == original[1]


def test_stop_disables_cycle_and_turns_off_relay():
    active = [(0, Cycle(True, 127, 480, 1080, 15, 15))]
    settings = TuyaDevices._changes("cycle_stop", {}, {"41": encode_cycles(active), "1": True})
    assert settings["1"] is False
    assert decode_cycles(settings["41"]) == [(0, Cycle(False, 127, 480, 1080, 15, 15))]


def test_created_command_is_deduplicated_across_local_and_firebase(tmp_path):
    class DeviceStub:
        devices = {
            "outlet": SimpleNamespace(kind="outlet"),
            "sensor": SimpleNamespace(kind="temperature_humidity"),
        }
        writes = 0

        def dispatch(self, alias, action, params):
            self.writes += 1
            return "done", "Confirmed", {"relay": True}

    app = SimpleNamespace(config=SimpleNamespace(
        local_database_path=str(tmp_path / "greenhouse.sqlite3"),
        dry_run=False,
        local_read_only=False,
    ))
    app_key = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"
    pi_key = "Hh0cGxoZGBcWFRQTEhEQDw4NDAsKCQgHBgUEAwIBAAA"
    crypto = CryptoBox(pi_key, app_key)
    adapter = DeviceStub()
    bridge = TuyaBridge(app, adapter, crypto)
    now = datetime.now(timezone.utc)
    data = {"command_id": "cmd-example", "target": "tuya.outlet", "action": "relay_set",
            "params": {"on": True}, "created_at": now.isoformat(),
            "expires_at": (now + timedelta(seconds=19)).isoformat()}
    first = bridge.execute(data, "local")
    packet = crypto._seal_payload(
        {"type": "local_request", "operation": "tuya_command", "command": data},
        direction="app_to_pi", ttl_sec=20,
    )
    assert first["status"] == "done"
    assert bridge._cloud_command("wrong-id", packet) is None
    assert bridge._cloud_command(data["command_id"], packet) == first
    with pytest.raises(ValueError):
        bridge.execute({**data, "command_id": "sensor-no-write", "target": "tuya.sensor"}, "local")
    assert adapter.writes == 1


def test_temperature_humidity_sensor_reports_only_telemetry():
    from threading import Lock

    device = Device("sensor", "Sensor", "192.168.0.2", "device-id", "0123456789abcdef", 3.3,
                    "temperature_humidity", sensor_dps=(("7", 10), ("8", 1)))
    plug = SimpleNamespace(status=lambda: {"dps": {"7": -58, "8": 66}})
    adapter = TuyaDevices.__new__(TuyaDevices)
    adapter.devices = {"sensor": device}
    adapter.states = {}
    adapter.state_lock = Lock()

    state = adapter._track("sensor", adapter._read(device, plug))
    assert state["temperature_c"] == -5.8
    assert state["humidity_pct"] == 66
    assert "relay" not in state
    assert adapter.dispatch("sensor", "relay_set", {"on": True})[0] == "rejected"

