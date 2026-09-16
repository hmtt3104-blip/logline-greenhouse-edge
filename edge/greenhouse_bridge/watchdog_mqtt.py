from __future__ import annotations

import logging
from threading import Event, Lock
from time import monotonic
from typing import Any

from .anomaly_watchdog import DeviceSnapshot, TopicSample, WatchdogSnapshot
from .watchdog_config import DeviceSpec, WatchdogConfig

try:
    import paho.mqtt.client as mqtt
except ImportError:  # pragma: no cover - depends on target runtime
    mqtt = None  # type: ignore[assignment]

LOGGER = logging.getLogger("greenhouse_bridge.watchdog.mqtt")


def _coerce_payload(payload: Any) -> Any:
    if isinstance(payload, bytes):
        return payload.decode("utf-8", errors="replace").strip()
    if isinstance(payload, str):
        return payload.strip()
    return payload


class WatchdogMqttListener:
    """Read-only MQTT subscriber that fills watchdog snapshots."""

    def __init__(self, cfg: WatchdogConfig) -> None:
        self.cfg = cfg
        self.device_specs: tuple[DeviceSpec, ...] = cfg.device_specs()
        self._lock = Lock()
        self._client: Any | None = None
        self._connected = Event()
        self._connect_error: str | None = None
        self._started_monotonic = monotonic()
        self._topics: dict[str, tuple[Any, float]] = {}

    def start(self) -> None:
        if mqtt is None:
            raise RuntimeError(
                "paho-mqtt is required for the watchdog MQTT listener. "
                "Install it from raspberry/requirements.txt on the target host."
            )

        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message
        self._client.connect(self.cfg.mqtt_host, self.cfg.mqtt_port, keepalive=60)
        self._client.loop_start()

        if not self._connected.wait(timeout=10):
            raise RuntimeError("Watchdog MQTT listener failed to connect within 10 seconds")
        if self._connect_error is not None:
            raise RuntimeError(self._connect_error)

    def stop(self) -> None:
        if self._client is None:
            return
        self._client.loop_stop()
        self._client.disconnect()
        self._client = None

    @property
    def is_connected(self) -> bool:
        return self._connected.is_set() and self._connect_error is None

    def snapshot(self) -> WatchdogSnapshot:
        now = monotonic()
        with self._lock:
            topics = dict(self._topics)

        def sample(topic: str) -> TopicSample:
            entry = topics.get(topic)
            if entry is None:
                return TopicSample(value=None, last_seen_monotonic=None)
            value, ts = entry
            return TopicSample(value=value, last_seen_monotonic=ts)

        devices: dict[str, DeviceSnapshot] = {}
        for spec in self.device_specs:
            prefix = spec.prefix.rstrip("/")
            telemetry_prefix = f"{prefix}/telemetry/"
            any_telemetry_seen = max(
                (ts for topic, (_value, ts) in topics.items() if topic.startswith(telemetry_prefix)),
                default=None,
            )
            devices[spec.key] = DeviceSnapshot(
                key=spec.key,
                label=spec.label,
                prefix=prefix,
                now_monotonic=now,
                status=sample(f"{prefix}/status"),
                any_telemetry_seen=any_telemetry_seen,
                temp=sample(f"{prefix}/telemetry/temp"),
                state=sample(f"{prefix}/telemetry/state"),
                mode=sample(f"{prefix}/telemetry/mode"),
                wifi_rssi=sample(f"{prefix}/telemetry/wifi_rssi"),
                sensor_errors=sample(f"{prefix}/telemetry/sensor_errors"),
                reset_reason=sample(f"{prefix}/telemetry/reset_reason"),
                zone1_temp=sample(f"{prefix}/telemetry/zone1/temp"),
                zone1_state=sample(f"{prefix}/telemetry/zone1/state"),
                zone2_temp=sample(f"{prefix}/telemetry/zone2/temp"),
                zone2_state=sample(f"{prefix}/telemetry/zone2/state"),
            )

        return WatchdogSnapshot(
            now_monotonic=now,
            started_monotonic=self._started_monotonic,
            devices=devices,
        )

    def subscribe_topics(self) -> tuple[str, ...]:
        topics: list[str] = []
        for spec in self.device_specs:
            prefix = spec.prefix.rstrip("/")
            topics.append(f"{prefix}/status")
            topics.append(f"{prefix}/telemetry/#")
        return tuple(topics)

    def _on_connect(
        self, client: Any, _userdata: Any, _flags: Any, reason_code: Any, _properties: Any
    ) -> None:
        code = self._reason_code_value(reason_code)
        if code != 0:
            self._connect_error = f"Watchdog MQTT connection failed with reason_code={reason_code}"
            self._connected.set()
            return

        self._connect_error = None
        for topic in self.subscribe_topics():
            client.subscribe(topic)
        LOGGER.info("Watchdog MQTT connected and subscribed to %s", self.subscribe_topics())
        self._connected.set()

    def _on_disconnect(self, _client: Any, _userdata: Any, *args: Any) -> None:
        self._connected.clear()
        reason_code = args[-2] if len(args) >= 2 else args[-1] if args else None
        LOGGER.warning("Watchdog MQTT disconnected reason_code=%s", reason_code)

    def _on_message(self, _client: Any, _userdata: Any, message: Any) -> None:
        topic = message.topic
        if topic.endswith("/events"):
            return
        value = _coerce_payload(message.payload)
        now = monotonic()
        with self._lock:
            self._topics[topic] = (value, now)

    @staticmethod
    def _reason_code_value(reason_code: Any) -> int:
        if isinstance(reason_code, int):
            return reason_code
        value = getattr(reason_code, "value", None)
        if isinstance(value, int):
            return value
        try:
            return int(reason_code)
        except Exception:
            return -1
