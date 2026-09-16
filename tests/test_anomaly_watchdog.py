from __future__ import annotations

import os

from greenhouse_bridge.anomaly_watchdog import (
    Alert,
    AlertTracker,
    DeviceSnapshot,
    TopicSample,
    WatchdogSnapshot,
    evaluate,
)
from greenhouse_bridge.watchdog_config import WatchdogConfig
from greenhouse_bridge.watchdog_firebase import WatchdogFirebaseWriter
from greenhouse_bridge.watchdog_mqtt import WatchdogMqttListener


def _cfg(**overrides) -> WatchdogConfig:
    cfg = WatchdogConfig(extra_device_prefixes="")
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


def _device(
    key: str = "g2",
    prefix: str = "farm/greenhouse2",
    now: float = 1000.0,
    seen: float | None = 1000.0,
) -> DeviceSnapshot:
    return DeviceSnapshot(
        key=key,
        label=key.upper(),
        prefix=prefix,
        now_monotonic=now,
        status=TopicSample("online", now),
        any_telemetry_seen=seen,
        temp=TopicSample(24.3, now),
        state=TopicSample("ПАУЗА", now),
        mode=TopicSample("АВТО", now),
        wifi_rssi=TopicSample(-60, now),
        sensor_errors=TopicSample(0, now),
    )


def _healthy_snapshot(now: float = 1000.0, started: float | None = None) -> WatchdogSnapshot:
    started = now if started is None else started
    g1 = _device("g1", "farm/greenhouse1", now, now)
    g1.zone1_temp = TopicSample(26.9, now)
    g1.zone1_state = TopicSample("ПАУЗА", now)
    g1.zone2_temp = TopicSample(27.6, now)
    g1.zone2_state = TopicSample("ПАУЗА", now)
    return WatchdogSnapshot(
        now_monotonic=now,
        started_monotonic=started,
        devices={
            "g1": g1,
            "g2": _device("g2", "farm/greenhouse2", now, now),
        },
    )


def test_healthy_snapshot_produces_no_alerts() -> None:
    assert evaluate(_cfg(), _healthy_snapshot()) == []


def test_ukrainian_auto_and_pause_are_valid_values() -> None:
    snap = _healthy_snapshot()
    snap.devices["g2"].mode = TopicSample("АВТО", snap.now_monotonic)
    snap.devices["g2"].state = TopicSample("ПАУЗА", snap.now_monotonic)
    codes = {alert.code for alert in evaluate(_cfg(), snap)}
    assert "MODE_NOT_AUTO" not in codes
    assert "STATE_UNKNOWN" not in codes


def test_ukrainian_extra_close_state_is_valid() -> None:
    snap = _healthy_snapshot()
    snap.devices["g2"].state = TopicSample("ДОТЯЖКА", snap.now_monotonic)
    codes = {alert.code for alert in evaluate(_cfg(), snap)}
    assert "STATE_UNKNOWN" not in codes


def test_startup_grace_suppresses_missing_initial_values() -> None:
    cfg = _cfg(startup_grace_sec=120)
    snap = WatchdogSnapshot(
        now_monotonic=30,
        started_monotonic=0,
        devices={"g2": _device("g2", "farm/greenhouse2", now=30, seen=None)},
    )
    assert evaluate(cfg, snap) == []


def test_stale_detection_after_grace() -> None:
    cfg = _cfg(startup_grace_sec=10, stale_warning_sec=90, stale_critical_sec=300)
    snap = _healthy_snapshot(now=5000, started=0)
    snap.devices["g1"].any_telemetry_seen = 4600
    alerts = evaluate(cfg, snap)
    assert ("g1", "MQTT_STALE", "CRITICAL") in {
        (alert.device, alert.code, alert.severity) for alert in alerts
    }


def test_low_rssi_warning_and_critical_are_exclusive() -> None:
    cfg = _cfg(rssi_warning=-80, rssi_critical=-90)
    snap = _healthy_snapshot()
    snap.devices["g2"].wifi_rssi = TopicSample(-94, snap.now_monotonic)
    codes = {(alert.device, alert.code, alert.severity) for alert in evaluate(cfg, snap)}
    assert ("g2", "WIFI_RSSI_CRITICAL", "CRITICAL") in codes
    assert ("g2", "WIFI_RSSI_WARNING", "WARNING") not in codes


def test_rssi_warning_uses_hysteresis_margin() -> None:
    cfg = _cfg(rssi_warning=-80, rssi_critical=-90, rssi_warning_hysteresis_db=3)
    snap = _healthy_snapshot()

    snap.devices["g2"].wifi_rssi = TopicSample(-82, snap.now_monotonic)
    codes = {(alert.device, alert.code, alert.severity) for alert in evaluate(cfg, snap)}
    assert ("g2", "WIFI_RSSI_WARNING", "WARNING") not in codes

    snap.devices["g2"].wifi_rssi = TopicSample(-83, snap.now_monotonic)
    codes = {(alert.device, alert.code, alert.severity) for alert in evaluate(cfg, snap)}
    assert ("g2", "WIFI_RSSI_WARNING", "WARNING") in codes


def test_extra_device_prefixes_include_third_esp() -> None:
    cfg = _cfg(extra_device_prefixes="g3=farm/greenhouse3")
    specs = cfg.device_specs()
    assert ("g3", "farm/greenhouse3") in {(spec.key, spec.prefix) for spec in specs}
    listener = WatchdogMqttListener(cfg)
    assert "farm/greenhouse3/status" in listener.subscribe_topics()
    assert "farm/greenhouse3/telemetry/#" in listener.subscribe_topics()


def test_env_numeric_parse_falls_back_safely(monkeypatch) -> None:
    monkeypatch.setenv("GREENHOUSE_WATCHDOG_MQTT_PORT", "bad")
    monkeypatch.setenv("GREENHOUSE_WATCHDOG_CHECK_INTERVAL_SEC", "")
    cfg = WatchdogConfig.from_env()
    assert cfg.mqtt_port == 1883
    assert cfg.check_interval_sec == 20.0


def test_mqtt_disconnect_marks_listener_offline() -> None:
    listener = WatchdogMqttListener(_cfg())
    listener._connected.set()
    listener._connect_error = None
    assert listener.is_connected is True
    listener._on_disconnect(None, None, 0)
    assert listener.is_connected is False


def test_status_offline_but_telemetry_alive() -> None:
    snap = _healthy_snapshot()
    snap.devices["g1"].status = TopicSample("offline", snap.now_monotonic)
    alerts = evaluate(_cfg(), snap)
    codes = {(alert.device, alert.code, alert.severity) for alert in alerts}
    assert ("g1", "STATUS_OFFLINE_BUT_TELEMETRY_ALIVE", "WARNING") in codes
    assert ("g1", "ESP_OFFLINE", "CRITICAL") not in codes


def test_mqtt_health_can_be_disabled_per_device() -> None:
    cfg = _cfg(
        mqtt_health_disabled_devices="g1",
        startup_grace_sec=10,
        stale_warning_sec=90,
        stale_critical_sec=300,
    )
    snap = _healthy_snapshot(now=5000, started=0)
    snap.devices["g1"].any_telemetry_seen = 0
    snap.devices["g1"].status = TopicSample("offline", snap.now_monotonic)
    snap.devices["g2"].any_telemetry_seen = 0
    snap.devices["g2"].status = TopicSample("offline", snap.now_monotonic)

    codes = {(alert.device, alert.code, alert.severity) for alert in evaluate(cfg, snap)}
    assert ("g1", "MQTT_STALE", "CRITICAL") not in codes
    assert ("g1", "ESP_OFFLINE", "CRITICAL") not in codes
    assert ("g2", "MQTT_STALE", "CRITICAL") in codes
    assert ("g2", "ESP_OFFLINE", "CRITICAL") in codes


def test_temp_invalid_sentinels() -> None:
    for bad_value in (None, float("nan"), -127.0, 85.0, "not-a-number"):
        snap = _healthy_snapshot(now=1000, started=0)
        snap.devices["g2"].temp = TopicSample(bad_value, snap.now_monotonic)
        codes = {(alert.device, alert.code, alert.zone) for alert in evaluate(_cfg(), snap)}
        assert ("g2", "TEMP_INVALID", "main") in codes


def test_dedup_and_resolve() -> None:
    cfg = _cfg(rssi_warning=-80, rssi_critical=-90)
    tracker = AlertTracker(resolved_ttl_sec=30.0)

    snap_bad = _healthy_snapshot(now=100, started=0)
    snap_bad.devices["g2"].wifi_rssi = TopicSample(-94, 100)
    tracker.update(evaluate(cfg, snap_bad), now_monotonic=100)
    assert tracker.active_count == 1

    snap_ok = _healthy_snapshot(now=110, started=0)
    current, resolved = tracker.update(evaluate(cfg, snap_ok), now_monotonic=110)
    assert len(resolved) == 1
    assert any(alert.status == "resolved" for alert in current)


class _FakeRef:
    def __init__(self, value=None) -> None:
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


def test_firebase_current_publish_preserves_ack() -> None:
    writer = object.__new__(WatchdogFirebaseWriter)
    writer.enabled = True
    writer._current_ref = _FakeRef({"g2_WIFI_RSSI_WARNING_device": {"ack": True}})
    alert = Alert(
        id="g2_WIFI_RSSI_WARNING_device",
        device="g2",
        zone="device",
        severity="WARNING",
        code="WIFI_RSSI_WARNING",
        title="test",
        message="test",
    )
    writer.publish_current_alerts([alert])
    assert writer._current_ref.value["g2_WIFI_RSSI_WARNING_device"]["ack"] is True
